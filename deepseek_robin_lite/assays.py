"""Experimental assay proposal stage."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.generation import generate_items, parse_items, summary_table
from deepseek_robin_lite.llm import call_deepseek
from deepseek_robin_lite.prompts import assay_detail_prompt, assay_generation_prompt, assay_pairwise_prompt
from deepseek_robin_lite.ranking import run_pairwise_ranking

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
    return parse_items(
        text, "assays", "strategy_name", "hypothesis_tested",
        (
            "system_model", "perturbation_readout", "positive_controls", "negative_controls",
            "expected_result_if_true", "alternative_interpretation", "priority", "replicate_logic",
            "reasoning",
        ),
    )


def _assay_summary_markdown(assays: list[dict[str, str]]) -> str:
    return summary_table("Assay", assays, {
        "strategy_name": "strategy",
        "hypothesis_tested": "hypothesis",
        "system_model": "model",
        "priority": "priority",
        "reasoning": "reasoning",
    })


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

    def build_detail(assay: dict[str, str]) -> tuple[str, str]:
        name = assay["strategy_name"]
        _set_evidence(
            config,
            evidence_store,
            " ".join([
                config.question_goal, name, assay["hypothesis_tested"],
                assay.get("system_model", ""), assay.get("perturbation_readout", ""),
            ]),
        )
        dry = (
            f"# Dry-run assay report: {name}\n\n"
            f"Hypothesis tested: {assay['hypothesis_tested']}\n\n"
            "Decision rule: dry-run placeholder.\n"
        )
        return assay_detail_prompt(config, assay), dry

    return generate_items(
        config, settings, client, run_dir,
        kind="assay", suffix=suffix, prompt=prompt,
        dry_response=dry_response_override or _dry_assay_json(config),
        parse=_parse_assays, render=_assay_summary_markdown,
        build_detail=build_detail, call=call_deepseek,
    )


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
