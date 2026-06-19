"""Closed-loop experimental feedback for DeepSeek Robin-lite.

This module approximates Robin's Finch-style experimental data feedback loop.
It does not reanalyze raw FCS or raw RNA-seq files with Edison. Instead, it
uses local tabular summaries plus DeepSeek to update the next hypothesis round.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.evidence import EvidenceStore
from deepseek_robin_lite.llm import call_deepseek
from deepseek_robin_lite.prompts import experimental_feedback_prompt
from deepseek_robin_lite.utils import write_text


def write_agent_architecture(run_dir: Path) -> str:
    """Write a plain-language map of the three-agent approximation."""

    text = """# DeepSeek Robin-lite Three-Agent Closed Loop

This run approximates Robin's multi-agent experimental loop with three local roles.

| Robin role | Original capability | DeepSeek Robin-lite approximation | Evidence boundary |
|---|---|---|---|
| Crow/Falcon-like literature and candidate agent | Literature search, candidate generation, detailed reports | DeepSeek generates search plans and hypotheses using local evidence plus Crossref source tables | Crossref proves records/DOIs exist; claims still need user review |
| Finch-like experimental data agent | Edison-backed analysis of flow cytometry, RNA-seq, and other experimental data | Local tabular summaries detect RNA-seq/flow/screen-like results and identify high-signal rows, effect directions, and statistical columns | Raw FCS/count-matrix reanalysis is not claimed unless the user provides processed tables |
| Closed-loop hypothesis update agent | Use experimental results to update the next round of hypotheses | DeepSeek receives candidate rankings, assay plans, and local experimental summaries, then promotes/demotes/retire hypotheses and proposes next experiments | Updates are constrained by the provided data summaries and local evidence |

The point is not to pretend Edison exists locally. The point is to preserve the scientific loop:

1. Search and synthesize literature leads.
2. Generate and rank hypotheses.
3. Analyze real experimental result tables.
4. Feed those results back into the next round of hypotheses and assays.
"""
    write_text(run_dir / "agent_architecture.md", text)
    return text


def generate_experimental_feedback(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir: Path,
    framing: str,
    mechanistic_map: str,
    candidates: str,
    candidate_rankings: str,
    assays: str,
    assay_rankings: str,
    evidence_store: EvidenceStore | None = None,
) -> str:
    """Generate next-round hypothesis updates from experimental data summaries."""

    closed_loop_dir = run_dir / "closed_loop"
    closed_loop_dir.mkdir(exist_ok=True)
    architecture = write_agent_architecture(run_dir)
    write_text(closed_loop_dir / "three_agent_architecture.md", architecture)

    if not config.closed_loop_update:
        text = (
            "# Closed-loop update skipped\n\n"
            "`closed_loop_update` is False, so no experimental feedback update was generated.\n"
        )
        write_text(closed_loop_dir / "experimental_feedback_update.md", text)
        return text

    if not config.data_analysis_context.strip():
        text = (
            "# Closed-loop update not available\n\n"
            "No local experimental data tables were provided in `DATA_FILE_PATHS`. "
            "The literature/candidate/assay workflow ran, but there is no real experimental "
            "feedback to use for next-round hypothesis updating.\n\n"
            "To activate the Finch-like loop, provide processed flow cytometry summaries, "
            "RNA-seq differential expression tables, screening hits, or other CSV/TSV "
            "experimental result tables.\n"
        )
        write_text(closed_loop_dir / "experimental_feedback_update.md", text)
        return text

    if evidence_store and config.use_local_evidence:
        config.evidence_context = evidence_store.format_context(
            f"experimental data feedback next hypothesis update {config.question_goal}",
            config.evidence_top_k,
        )

    prompt = experimental_feedback_prompt(
        config,
        framing=framing,
        mechanistic_map=mechanistic_map,
        candidates=candidates,
        candidate_rankings=candidate_rankings,
        assays=assays,
        assay_rankings=assay_rankings,
    )
    write_text(run_dir / "prompts" / "closed_loop_experimental_feedback.md", prompt)
    try:
        feedback = call_deepseek(client, settings, prompt)
    except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
        feedback = (
            "# Closed-loop feedback unavailable\n\n"
            f"DeepSeek call failed after retries: {exc}\n"
        )
    config.experimental_feedback_context = feedback
    write_text(closed_loop_dir / "experimental_feedback_update.md", feedback)

    manifest = _make_manifest(config, feedback)
    write_text(closed_loop_dir / "closed_loop_manifest.md", manifest)
    return feedback


def _make_manifest(config: RobinLiteConfiguration, feedback: str) -> str:
    data_files = "\n".join(f"- {path}" for path in config.data_file_paths) or "- [none]"
    return f"""# Closed-loop Manifest

## Inputs treated as experimental feedback

{data_files}

## Experimental result goal

{config.experimental_result_goal or "[not separately specified]"}

## Update status

- Closed-loop update enabled: {config.closed_loop_update}
- Local data context length: {len(config.data_analysis_context)} characters
- Feedback report length: {len(feedback)} characters

## Interpretation boundary

This file records a Finch-like local approximation. It uses provided tabular
experimental results and model-based interpretation; it does not claim Edison
or Finch raw-data analysis was run locally.
"""

