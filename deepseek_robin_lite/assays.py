"""Experimental assay proposal stage."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.debug_log import log_exception, log_info
from deepseek_robin_lite.llm import call_deepseek
from deepseek_robin_lite.prompts import assay_detail_prompt, assay_generation_prompt, assay_pairwise_prompt
from deepseek_robin_lite.ranking import run_pairwise_ranking
from deepseek_robin_lite.utils import parse_jsonl_items, read_cached, slugify, write_text

if TYPE_CHECKING:
    from deepseek_robin_lite.evidence import EvidenceStore


def _set_evidence(config: RobinLiteConfiguration, evidence_store: EvidenceStore | None, query: str) -> None:
    if evidence_store and config.use_local_evidence:
        config.evidence_context = evidence_store.format_context(query, config.evidence_top_k)


def _dry_assay_json(config: RobinLiteConfiguration) -> str:
    # JSONL format: one object per line for truncation-safe streaming.
    lines: list[str] = []
    for index in range(1, config.assay_count + 1):
        lines.append(
            json.dumps(
                {
                    "strategy_name": f"DryRunAssay{index}",
                    "hypothesis_tested": f"Dry-run hypothesis {index}.",
                    "system_model": "Dry-run model.",
                    "perturbation_readout": "Dry-run perturbation/readout.",
                    "positive_controls": "Dry-run positive controls.",
                    "negative_controls": "Dry-run negative controls.",
                    "expected_result_if_true": "Dry-run expected result.",
                    "alternative_interpretation": "Dry-run alternative interpretation.",
                    "priority": "medium",
                    "replicate_logic": "Dry-run replicate logic.",
                    "reasoning": "Placeholder reasoning generated without an API call.",
                }
            )
        )
    return "\n".join(lines)


def _parse_assays(text: str) -> list[dict[str, str]]:
    items = parse_jsonl_items(text, item_key="assays")
    assays: list[dict[str, str]] = []
    for item in items:
        assay = {str(k): str(v) for k, v in item.items()}
        if assay.get("strategy_name"):
            assays.append(assay)
    if not assays:
        raise ValueError("No assays parsed from DeepSeek response")
    return assays


def _assay_summary_markdown(assays: list[dict[str, str]]) -> str:
    lines = [
        "# Assay Summary",
        "",
        "| rank | strategy | hypothesis | model | priority | reasoning |",
        "|---:|---|---|---|---|---|",
    ]
    for index, assay in enumerate(assays, start=1):
        lines.append(
            "| {rank} | {strategy} | {hypothesis} | {model} | {priority} | {reasoning} |".format(
                rank=index,
                strategy=assay.get("strategy_name", ""),
                hypothesis=assay.get("hypothesis_tested", "").replace("\n", " "),
                model=assay.get("system_model", "").replace("\n", " "),
                priority=assay.get("priority", ""),
                reasoning=assay.get("reasoning", "").replace("\n", " "),
            )
        )
    return "\n".join(lines) + "\n"


def generate_assays(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir,
    candidate_text: str,
    evidence_store: EvidenceStore | None = None,
    *,
    suffix: str = "",
    prompt_override: str | None = None,
    dry_response_override: str | None = None,
) -> dict[str, object]:
    _set_evidence(config, evidence_store, f"assay validation experiment {config.question_goal} {candidate_text[:1000]}")
    prompt = prompt_override or assay_generation_prompt(config, candidate_text)
    base_dir = run_dir / f"assay_hypotheses{suffix}"
    base_dir.mkdir(exist_ok=True)
    prompt_path = run_dir / "prompts" / f"assay_generation{suffix}.md"
    raw_path = base_dir / "assay_generation_raw.json"
    summary_path = base_dir / "assay_generation_summary.md"
    write_text(prompt_path, prompt)

    text = read_cached(raw_path, config.resume_existing)
    if text is None:
        try:
            text = call_deepseek(
                client,
                settings,
                prompt,
                dry_run_response=dry_response_override or _dry_assay_json(config),
            )
        except BaseException as exc:  # noqa: BLE001 v2.1.4.1
            # Same regression as in candidates.py: do NOT fall back to dry-run
            # placeholders. A real assay-generation failure must reach the
            # cycle-level safety net so the user sees ``cycle_failed.txt`` and
            # can resume from cache when the API is back.
            log_exception("assays.generate_assays: assay generation call", exc)
            write_text(base_dir / "assay_generation_failure.txt", str(exc))
            raise
        write_text(raw_path, text)
    assays = _parse_assays(text)
    summary = _assay_summary_markdown(assays)
    write_text(summary_path, summary)

    detail_dir = base_dir / "detailed"
    detail_dir.mkdir(exist_ok=True)
    details: list[str] = []
    pending_prompts: list[str] = []
    pending_dry: list[str] = []
    pending_paths = []
    pending_assays: list[dict[str, str]] = []
    for index, assay in enumerate(assays[: config.detailed_assay_count], start=1):
        name = assay.get("strategy_name", f"assay_{index}")
        _set_evidence(
            config,
            evidence_store,
            " ".join(
                [
                    config.question_goal,
                    name,
                    assay.get("hypothesis_tested", ""),
                    assay.get("system_model", ""),
                    assay.get("perturbation_readout", ""),
                ]
            ),
        )
        detail_prompt = assay_detail_prompt(config, assay)
        write_text(run_dir / "prompts" / f"assay_detail{suffix}_{index:02d}_{slugify(name)}.md", detail_prompt)
        detail_path = detail_dir / f"assay_{index:02d}_{slugify(name)}.md"
        detail_text = read_cached(detail_path, config.resume_existing)
        if detail_text is not None:
            assay["detailed_report"] = detail_text
            details.append(detail_text)
            continue
        pending_prompts.append(detail_prompt)
        pending_dry.append(
            f"# Dry-run assay report: {name}\n\n"
            f"Hypothesis tested: {assay.get('hypothesis_tested', '')}\n\n"
            "Decision rule: dry-run placeholder.\n"
        )
        pending_paths.append(detail_path)
        pending_assays.append(assay)

    # v2.1.4: serial + per-iteration persistence. See candidates.py for full
    # rationale.
    total = len(pending_prompts)
    if total:
        msg = f"Generating {total} assay detail report(s) (serial mode)"
        print(f"  → {msg}...")
        log_info(f"assays: {msg}")
    for i, (prompt_text, dry, assay, detail_path) in enumerate(
        zip(pending_prompts, pending_dry, pending_assays, pending_paths, strict=True),
        start=1,
    ):
        name = assay.get("strategy_name", f"assay_{i}")
        print(f"    ({i}/{total}) {name[:80]}")
        try:
            detail_text = call_deepseek(
                client, settings, prompt_text, dry_run_response=dry
            )
        except BaseException as exc:  # noqa: BLE001 v2.1.4
            log_exception(
                f"assays.generate_assays: detail {i}/{total} ({name!r})", exc
            )
            detail_text = (
                f"# Assay detail unavailable\n\n"
                f"DeepSeek call failed for assay **{name}**.\n\n"
                f"Error: `{type(exc).__name__}: {exc}`\n\n"
                f"See `debug/robin.log` for the full traceback.\n"
            )
            print(f"      ⚠️  failed ({type(exc).__name__}): {exc}")
            write_text(detail_path, detail_text)
            assay["detailed_report"] = detail_text
            details.append(detail_text)
            if not isinstance(exc, Exception):
                raise
            continue
        write_text(detail_path, detail_text)
        assay["detailed_report"] = detail_text
        details.append(detail_text)

    return {"items": assays, "summary": summary, "details": "\n\n".join(details)}


def rank_assays(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir,
    assays: list[dict[str, str]],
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
                    left.get("strategy_name", ""),
                    left.get("hypothesis_tested", ""),
                    right.get("strategy_name", ""),
                    right.get("hypothesis_tested", ""),
                ]
            ),
        )
        return assay_pairwise_prompt(config, left, right)

    return run_pairwise_ranking(
        items=assays,
        settings=settings,
        client=client,
        run_dir=run_dir,
        prompt_builder=build_prompt,
        item_name_key="strategy_name",
        output_prefix=f"assay{suffix}",
        n_games=config.ranking_pair_count,
        resume_existing=config.resume_existing,
    )
