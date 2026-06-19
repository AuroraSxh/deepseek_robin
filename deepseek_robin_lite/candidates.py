"""Candidate generation and ranking stages."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.debug_log import log_exception, log_info
from deepseek_robin_lite.llm import call_deepseek
from deepseek_robin_lite.prompts import (
    candidate_detail_prompt,
    candidate_generation_prompt,
    candidate_pairwise_prompt,
)
from deepseek_robin_lite.ranking import run_pairwise_ranking
from deepseek_robin_lite.utils import parse_jsonl_items, read_cached, slugify, write_text

if TYPE_CHECKING:
    from deepseek_robin_lite.evidence import EvidenceStore


def _set_evidence(config: RobinLiteConfiguration, evidence_store: EvidenceStore | None, query: str) -> None:
    if evidence_store and config.use_local_evidence:
        config.evidence_context = evidence_store.format_context(query, config.evidence_top_k)


def _dry_candidate_json(config: RobinLiteConfiguration) -> str:
    # JSONL format: one object per line for truncation-safe streaming.
    lines: list[str] = []
    for index in range(1, config.candidate_count + 1):
        lines.append(
            json.dumps(
                {
                    "candidate": f"DryRunCandidate{index}",
                    "candidate_type": "hypothesis",
                    "hypothesis": f"Dry-run falsifiable hypothesis {index}.",
                    "reasoning": "Placeholder reasoning generated without an API call.",
                    "evidence_basis": "Dry-run evidence placeholder.",
                    "main_risk": "Dry-run risk placeholder.",
                    "decisive_validation": "Dry-run validation placeholder.",
                }
            )
        )
    return "\n".join(lines)


def _parse_candidates(text: str) -> list[dict[str, str]]:
    items = parse_jsonl_items(text, item_key="candidates")
    candidates: list[dict[str, str]] = []
    for item in items:
        candidate = {str(k): str(v) for k, v in item.items()}
        if candidate.get("candidate"):
            candidates.append(candidate)
    if not candidates:
        raise ValueError("No candidates parsed from DeepSeek response")
    return candidates


def _candidate_summary_markdown(candidates: list[dict[str, str]]) -> str:
    lines = [
        "# Candidate Summary",
        "",
        "| rank | candidate | type | hypothesis | main risk | decisive validation |",
        "|---:|---|---|---|---|---|",
    ]
    for index, candidate in enumerate(candidates, start=1):
        lines.append(
            "| {rank} | {candidate} | {type} | {hypothesis} | {risk} | {validation} |".format(
                rank=index,
                candidate=candidate.get("candidate", ""),
                type=candidate.get("candidate_type", ""),
                hypothesis=candidate.get("hypothesis", "").replace("\n", " "),
                risk=candidate.get("main_risk", "").replace("\n", " "),
                validation=candidate.get("decisive_validation", "").replace("\n", " "),
            )
        )
    return "\n".join(lines) + "\n"


def generate_candidates(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir,
    evidence_store: EvidenceStore | None = None,
    *,
    suffix: str = "",
    prompt_override: str | None = None,
    dry_response_override: str | None = None,
) -> dict[str, object]:
    _set_evidence(config, evidence_store, f"candidate generation {config.question_goal}")
    prompt = prompt_override or candidate_generation_prompt(config)
    base_dir = run_dir / f"candidate_hypotheses{suffix}"
    base_dir.mkdir(exist_ok=True)
    prompt_path = run_dir / "prompts" / f"candidate_generation{suffix}.md"
    raw_path = base_dir / "candidate_generation_raw.json"
    summary_path = base_dir / "candidate_generation_summary.md"
    write_text(prompt_path, prompt)

    text = read_cached(raw_path, config.resume_existing)
    if text is None:
        try:
            text = call_deepseek(
                client,
                settings,
                prompt,
                dry_run_response=dry_response_override or _dry_candidate_json(config),
            )
        except BaseException as exc:  # noqa: BLE001 v2.1.4.1
            # v2.1.4 first cut would fall back to ``_dry_candidate_json`` here.
            # That was wrong: silently substituting eight placeholder candidates
            # ("DryRunCandidate1..8") meant every downstream stage (Falcon,
            # ranking, assays) burned tokens on bogus inputs and the user only
            # noticed the run was junk after seeing DryRun* in the output.
            # Now we record the failure and re-raise so the cycle-level safety
            # net writes ``cycle_failed.txt`` with a real traceback — the user
            # can then ``cli cycle --continue-from <run_id>`` once the network
            # is back, and the cached prior stages (data_analysis, framing,
            # literature, mechanistic_map) will be reused.
            log_exception("candidates.generate_candidates: candidate generation call", exc)
            write_text(base_dir / "candidate_generation_failure.txt", str(exc))
            raise
        write_text(raw_path, text)
    candidates = _parse_candidates(text)
    summary = _candidate_summary_markdown(candidates)
    write_text(summary_path, summary)

    detail_dir = base_dir / "detailed"
    detail_dir.mkdir(exist_ok=True)
    details: list[str] = []
    pending_prompts: list[str] = []
    pending_dry: list[str] = []
    pending_paths = []
    pending_candidates: list[dict[str, str]] = []
    for index, candidate in enumerate(candidates[: config.detailed_candidate_count], start=1):
        name = candidate.get("candidate", f"candidate_{index}")
        _set_evidence(
            config,
            evidence_store,
            " ".join(
                [
                    config.question_goal,
                    name,
                    candidate.get("hypothesis", ""),
                    candidate.get("reasoning", ""),
                ]
            ),
        )
        detail_prompt = candidate_detail_prompt(config, candidate)
        write_text(run_dir / "prompts" / f"candidate_detail{suffix}_{index:02d}_{slugify(name)}.md", detail_prompt)
        detail_path = detail_dir / f"candidate_{index:02d}_{slugify(name)}.md"
        detail_text = read_cached(detail_path, config.resume_existing)
        if detail_text is not None:
            candidate["detailed_report"] = detail_text
            details.append(detail_text)
            continue
        pending_prompts.append(detail_prompt)
        pending_dry.append(
            f"# Dry-run candidate report: {name}\n\n"
            f"Hypothesis: {candidate.get('hypothesis', '')}\n\n"
            "Evidence basis: dry-run placeholder.\n"
        )
        pending_paths.append(detail_path)
        pending_candidates.append(candidate)

    # v2.1.4: serial detail calls with *per-iteration* persistence. Earlier
    # we accumulated into a list and wrote everything at loop end; codex
    # review flagged that a mid-loop hang loses already-completed work and
    # forces a re-spend on resume. Each detail is now written as soon as it
    # is produced (success or placeholder), so ``candidate_hypotheses/detailed/``
    # always reflects the truthful progress on disk.
    total = len(pending_prompts)
    if total:
        msg = f"Generating {total} candidate detail report(s) (serial mode)"
        print(f"  → {msg}...")
        log_info(f"candidates: {msg}")
    for i, (prompt_text, dry, candidate, detail_path) in enumerate(
        zip(pending_prompts, pending_dry, pending_candidates, pending_paths, strict=True),
        start=1,
    ):
        name = candidate.get("candidate", f"candidate_{i}")
        print(f"    ({i}/{total}) {name[:80]}")
        try:
            detail_text = call_deepseek(
                client, settings, prompt_text, dry_run_response=dry
            )
        except BaseException as exc:  # noqa: BLE001 v2.1.4
            log_exception(
                f"candidates.generate_candidates: detail {i}/{total} ({name!r})", exc
            )
            detail_text = (
                f"# Candidate detail unavailable\n\n"
                f"DeepSeek call failed for candidate **{name}**.\n\n"
                f"Error: `{type(exc).__name__}: {exc}`\n\n"
                f"See `debug/robin.log` for the full traceback.\n"
            )
            print(f"      ⚠️  failed ({type(exc).__name__}): {exc}")
            write_text(detail_path, detail_text)
            candidate["detailed_report"] = detail_text
            details.append(detail_text)
            if not isinstance(exc, Exception):
                raise
            continue
        # Success path: persist immediately so resume sees it.
        write_text(detail_path, detail_text)
        candidate["detailed_report"] = detail_text
        details.append(detail_text)

    return {"items": candidates, "summary": summary, "details": "\n\n".join(details)}


def rank_candidates(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir,
    candidates: list[dict[str, str]],
    evidence_store: EvidenceStore | None = None,
    *,
    suffix: str = "",
) -> str:
    def build_prompt(left: dict[str, str], right: dict[str, str]) -> str:
        _set_evidence(
            config,
            evidence_store,
            " ".join(
                [
                    config.question_goal,
                    left.get("candidate", ""),
                    left.get("hypothesis", ""),
                    right.get("candidate", ""),
                    right.get("hypothesis", ""),
                ]
            ),
        )
        return candidate_pairwise_prompt(config, left, right)

    return run_pairwise_ranking(
        items=candidates,
        settings=settings,
        client=client,
        run_dir=run_dir,
        prompt_builder=build_prompt,
        item_name_key="candidate",
        output_prefix=f"candidate{suffix}",
        n_games=config.ranking_pair_count,
        resume_existing=config.resume_existing,
    )
