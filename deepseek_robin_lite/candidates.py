"""Candidate generation and ranking stages."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.generation import generate_items, parse_items, summary_table
from deepseek_robin_lite.llm import call_deepseek
from deepseek_robin_lite.prompts import (
    candidate_detail_prompt,
    candidate_generation_prompt,
    candidate_pairwise_prompt,
)
from deepseek_robin_lite.ranking import run_pairwise_ranking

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
    return parse_items(
        text, "candidates", "candidate", "hypothesis",
        ("candidate_type", "reasoning", "evidence_basis", "main_risk", "decisive_validation"),
    )


def _candidate_summary_markdown(candidates: list[dict[str, str]]) -> str:
    return summary_table("Candidate", candidates, {
        "candidate": "candidate",
        "candidate_type": "type",
        "hypothesis": "hypothesis",
        "main_risk": "main risk",
        "decisive_validation": "decisive validation",
    })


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

    def build_detail(candidate: dict[str, str]) -> tuple[str, str]:
        name = candidate["candidate"]
        _set_evidence(
            config,
            evidence_store,
            " ".join([config.question_goal, name, candidate["hypothesis"], candidate.get("reasoning", "")]),
        )
        dry = (
            f"# Dry-run candidate report: {name}\n\n"
            f"Hypothesis: {candidate['hypothesis']}\n\n"
            "Evidence basis: dry-run placeholder.\n"
        )
        return candidate_detail_prompt(config, candidate), dry

    return generate_items(
        config, settings, client, run_dir,
        kind="candidate", suffix=suffix, prompt=prompt,
        dry_response=dry_response_override or _dry_candidate_json(config),
        parse=_parse_candidates, render=_candidate_summary_markdown,
        build_detail=build_detail, call=call_deepseek,
    )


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
