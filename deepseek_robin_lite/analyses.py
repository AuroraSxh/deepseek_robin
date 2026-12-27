"""Research framing and mechanistic-analysis stages."""

from __future__ import annotations

from typing import TYPE_CHECKING

from openai import OpenAI

from deepseek_robin_lite.citation_audit import audit_downstream
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.llm import call_deepseek
from deepseek_robin_lite.prompts import (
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
    text = call_deepseek(client, settings, prompt, dry_run_response="# Dry run: research_framing")
    text = audit_downstream(text, run_dir, config, "research_framing")
    write_text(run_dir / "analyses" / "research_framing.md", text)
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
    text = call_deepseek(client, settings, prompt, dry_run_response="# Dry run: mechanistic_map")
    text = audit_downstream(text, run_dir, config, "mechanistic_map")
    write_text(run_dir / "analyses" / "mechanistic_map.md", text)
    return text
