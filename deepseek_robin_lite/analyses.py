"""Research framing and mechanistic-analysis stages."""

from __future__ import annotations

from typing import TYPE_CHECKING

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.llm import call_deepseek
from deepseek_robin_lite.prompts import (
    literature_strategy_prompt,
    mechanistic_map_prompt,
    research_framing_prompt,
)
from deepseek_robin_lite.utils import write_text

if TYPE_CHECKING:
    from deepseek_robin_lite.evidence import EvidenceStore


def _set_evidence(config: RobinLiteConfiguration, evidence_store: EvidenceStore | None, query: str) -> None:
    if evidence_store and config.use_local_evidence:
        config.evidence_context = evidence_store.format_context(query, config.evidence_top_k)


def generate_research_framing(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir,
    evidence_store: EvidenceStore | None = None,
) -> str:
    _set_evidence(config, evidence_store, config.question_goal)
    prompt = research_framing_prompt(config)
    write_text(run_dir / "prompts" / "research_framing.md", prompt)
    try:
        text = call_deepseek(client, settings, prompt)
    except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
        text = f"# Research framing unavailable\n\nDeepSeek call failed after retries: {exc}\n"
    write_text(run_dir / "analyses" / "research_framing.md", text)
    return text


def generate_literature_strategy(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir,
    evidence_store: EvidenceStore | None = None,
) -> str:
    _set_evidence(config, evidence_store, f"literature strategy {config.question_goal}")
    prompt = literature_strategy_prompt(config)
    write_text(run_dir / "prompts" / "literature_strategy.md", prompt)
    text = call_deepseek(client, settings, prompt)
    write_text(run_dir / "literature_strategy" / "query_plan.md", text)
    return text


def generate_mechanistic_map(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir,
    evidence_store: EvidenceStore | None = None,
) -> str:
    _set_evidence(config, evidence_store, f"mechanism causal model {config.question_goal}")
    prompt = mechanistic_map_prompt(config)
    write_text(run_dir / "prompts" / "mechanistic_map.md", prompt)
    try:
        text = call_deepseek(client, settings, prompt)
    except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
        text = f"# Mechanistic map unavailable\n\nDeepSeek call failed after retries: {exc}\n"
    write_text(run_dir / "analyses" / "mechanistic_map.md", text)
    return text
