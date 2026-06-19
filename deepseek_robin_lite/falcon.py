"""Falcon-style per-candidate deep reports (P1-4).

For each high-priority candidate (or assay), this module:
1. Asks DeepSeek to propose ``falcon_subqueries`` mechanistic sub-queries.
2. Runs each sub-query through the Round-2 abstract + full-text pipeline.
3. Synthesizes a Falcon-style deep report grounded ONLY in retrieved papers.

The outputs land in Robin-aligned directories:
- therapeutic_candidate_detailed_hypotheses/
- therapeutic_candidate_literature_reviews/
- experimental_assay_detailed_hypotheses/
- experimental_assay_literature_reviews/
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.literature_sources import (
    Paper,
    fetch_fulltext,
    rerank_papers,
    search_abstracts,
)
from deepseek_robin_lite.llm import call_deepseek, parse_json_strict
from deepseek_robin_lite.prompts import (
    ASSAY_REPORT_SECTIONS,
    CANDIDATE_REPORT_SECTIONS,
    falcon_assay_detailed_prompt,
    falcon_detailed_report_prompt,
    falcon_section_prompt,
    falcon_subquery_prompt,
    falcon_subquery_review_prompt,
)
from deepseek_robin_lite.utils import slugify, write_text


def _propose_subqueries(
    client: OpenAI,
    settings: DeepSeekSettings,
    config: RobinLiteConfiguration,
    item: dict[str, str],
    n_subqueries: int,
) -> list[dict[str, str]]:
    prompt = falcon_subquery_prompt(config, item, n_subqueries)
    topic = item.get("candidate") or item.get("strategy_name", "topic")
    dry = json.dumps(
        {
            "subqueries": [
                {
                    "query": f"{topic} mechanism {i}",
                    "facet": "molecular mechanism",
                    "why_it_matters": "Dry-run sub-query placeholder.",
                }
                for i in range(1, max(1, n_subqueries) + 1)
            ]
        }
    )
    try:
        text = call_deepseek(client, settings, prompt, dry_run_response=dry)
    except Exception:  # noqa: BLE001 v2.1.3 wider net
        # DeepSeek unreachable: fall back to a deterministic topic-based query
        # so the Falcon pipeline keeps moving on the remaining candidates.
        return [
            {
                "query": f"{topic} mechanism",
                "facet": "molecular mechanism",
                "why_it_matters": "Fallback sub-query after DeepSeek failure.",
            }
        ][: max(1, n_subqueries)]
    payload = parse_json_strict(text)
    if not isinstance(payload, dict) or not isinstance(payload.get("subqueries"), list):
        return []
    subqueries: list[dict[str, str]] = []
    for entry in payload["subqueries"]:
        if isinstance(entry, dict) and entry.get("query"):
            subqueries.append({k: str(v) for k, v in entry.items()})
    return subqueries[:n_subqueries]


def _format_paper_block(index: int, paper: Paper, fulltext: str, tier: str) -> str:
    lines = [
        f"[P{index}] {paper.title or '(no title)'}",
        f"  Source tier: {tier}",
    ]
    if paper.pmid:
        lines.append(f"  PMID: {paper.pmid}")
    if paper.doi:
        lines.append(f"  DOI: {paper.doi}")
    if paper.journal or paper.year:
        lines.append(f"  Venue: {paper.journal} ({paper.year})")
    abstract = (paper.abstract or "").strip() or "[no abstract]"
    lines.append("  Abstract:")
    lines.append("    " + abstract.replace("\n", "\n    "))
    if fulltext:
        lines.append("  Full-text excerpt:")
        lines.append("    " + fulltext.replace("\n", "\n    "))
    return "\n".join(lines)


def _retrieve_evidence(
    config: RobinLiteConfiguration,
    subqueries: list[dict[str, str]],
    *,
    per_query_top_k: int | None = None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Retrieve abstracts + (optionally) full text for each subquery.

    Returns ``(combined_evidence_block, audit, per_subquery_evidence)``:
    - ``per_subquery_evidence`` is a list of dicts ``{"subquery": ..., "block":
      str, "papers": [audit rows]}`` for narrative-review generation.
    """

    if per_query_top_k is None:
        per_query_top_k = config.falcon_per_subquery_top_k

    evidence_blocks: list[str] = []
    audit: list[dict[str, Any]] = []
    per_subquery_evidence: list[dict[str, Any]] = []
    paper_index = 1
    highest_tier = "abstract_only"
    tier_rank = {
        "pmc_oa": 4,
        "europepmc_fulltext": 3,
        "unpaywall_pdf": 2,
        "biorxiv": 1,
        "abstract_only": 0,
    }
    for subquery in subqueries:
        query_text = subquery.get("query", "")
        if not query_text:
            continue
        papers = search_abstracts(
            query_text,
            limit=max(per_query_top_k * 4, 12),
            cache_dir=config.literature_cache_dir,
            email=config.literature_email,
            use_pubmed=config.literature_use_pubmed,
            use_crossref=config.literature_use_crossref,
            use_semantic_scholar=config.literature_use_semantic_scholar,
        )
        top = rerank_papers(query_text, papers, top_k=per_query_top_k)
        subquery_paper_blocks: list[str] = []
        subquery_audit: list[dict[str, Any]] = []
        subquery_start_idx = paper_index
        for paper in top:
            fulltext = ""
            tier = "abstract_only"
            if config.use_fulltext_round2:
                result = fetch_fulltext(
                    paper,
                    cache_dir=config.literature_cache_dir,
                    email=config.literature_email,
                    max_chars=config.fulltext_max_chars,
                )
                fulltext = result.text
                tier = result.tier
            block = _format_paper_block(paper_index, paper, fulltext, tier)
            evidence_blocks.append(block)
            subquery_paper_blocks.append(block)
            row = {
                "subquery": query_text,
                "facet": subquery.get("facet", ""),
                "paper_index": paper_index,
                "pmid": paper.pmid,
                "doi": paper.doi,
                "title": paper.title,
                "journal": paper.journal,
                "year": paper.year,
                "authors": paper.authors,
                "url": paper.pubmed_url,
                "tier": tier,
            }
            audit.append(row)
            subquery_audit.append(row)
            if tier_rank.get(tier, 0) > tier_rank.get(highest_tier, 0):
                highest_tier = tier
            paper_index += 1
        per_subquery_evidence.append(
            {
                "subquery": subquery,
                "block": "\n\n".join(subquery_paper_blocks)
                if subquery_paper_blocks
                else "[No retrieved evidence for this sub-query.]",
                "papers": subquery_audit,
                "paper_start_index": subquery_start_idx,
            }
        )
    if not evidence_blocks:
        return "[No retrieved evidence for this candidate.]", audit, per_subquery_evidence
    header = f"# Highest source tier reached: {highest_tier}\n\n"
    return header + "\n\n".join(evidence_blocks), audit, per_subquery_evidence


def _generate_sectioned_report(
    client: OpenAI,
    settings: DeepSeekSettings,
    config: RobinLiteConfiguration,
    parent_item: dict[str, str],
    evidence_block: str,
    *,
    sections: list[tuple[str, str]],
    opener: str,
    dry_topic: str,
) -> str:
    """Generate a Falcon report section-by-section and concatenate.

    Each section is its own DeepSeek call with the prior sections supplied as
    context, eliminating long-context truncation. Failed sections degrade to
    "[section unavailable]" rather than crashing the report.
    """

    prior_sections: list[tuple[str, str]] = []
    section_parts: list[str] = [opener]
    for section_title, section_brief in sections:
        is_first = not prior_sections
        prompt = falcon_section_prompt(
            config,
            parent_item,
            evidence_block,
            section_title,
            section_brief,
            prior_sections,
            opener if is_first else "",
        )
        try:
            text = call_deepseek(
                client,
                settings,
                prompt,
                dry_run_response=f"## {section_title}\n\n[Dry-run {dry_topic} {section_title} placeholder]",
                long_response=True,
            )
        except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
            text = f"## {section_title}\n\n[Section unavailable: {exc}]"
        # Defensive: ensure the section header line is present at the top.
        if not text.lstrip().startswith(f"## {section_title}"):
            text = f"## {section_title}\n\n{text.strip()}"
        section_parts.append(text.strip())
        prior_sections.append((section_title, text.strip()))
    return "\n\n".join(part for part in section_parts if part.strip())


def _format_references_section(audit: list[dict[str, Any]]) -> str:
    """Render an APA-ish References section to append to a Falcon report."""

    if not audit:
        return ""
    lines = ["", "## References", ""]
    for entry in audit:
        idx = entry.get("paper_index", "?")
        authors_list = entry.get("authors") or []
        authors = ", ".join(authors_list[:4]) + (" et al." if len(authors_list) > 4 else "")
        year = entry.get("year", "")
        title = entry.get("title", "")
        journal = entry.get("journal", "")
        doi = entry.get("doi", "")
        pmid = entry.get("pmid", "")
        url = entry.get("url", "")
        parts: list[str] = []
        if authors:
            parts.append(authors)
        if year:
            parts.append(f"({year})")
        if title:
            parts.append(title)
        if journal:
            parts.append(journal)
        if doi:
            parts.append(f"DOI: {doi}")
        if pmid:
            parts.append(f"PMID: {pmid}")
        if url:
            parts.append(url)
        citation = ". ".join(parts) or "[citation unavailable]"
        lines.append(f"{idx}. {citation}")
    return "\n".join(lines) + "\n"


def _write_per_query_review(
    client: OpenAI,
    settings: DeepSeekSettings,
    config: RobinLiteConfiguration,
    run_dir: Path,
    literature_dir_name: str,
    parent_item: dict[str, str],
    per_subquery_evidence: list[dict[str, Any]],
    item_index: int,
) -> None:
    """Robin-style per-query literature review files (query_N_M_<verb>.txt).

    For each sub-query, calls DeepSeek to produce a ~1000-word PaperQA-style
    narrative review grounded in the abstracts retrieved for that sub-query.
    Falls back to an audit-metadata listing on failure.
    """

    if not per_subquery_evidence:
        return
    literature_dir = run_dir / literature_dir_name
    literature_dir.mkdir(exist_ok=True)

    for q_idx, entry in enumerate(per_subquery_evidence, start=1):
        subquery = entry["subquery"]
        evidence_block = entry["block"]
        papers = entry["papers"]
        query_text = subquery.get("query", "")
        first_word = _first_meaningful_word(query_text) or f"query{q_idx}"
        path = literature_dir / f"query_{item_index}_{q_idx}_{first_word}.txt"

        if not papers:
            # No abstracts retrieved → degrade to a thin audit stub honestly.
            path.write_text(
                "\n".join(
                    [
                        f"Query: {query_text}",
                        "",
                        f"Facet: {subquery.get('facet', '')}",
                        f"Why it matters: {subquery.get('why_it_matters', '')}",
                        "",
                        "Retrieved evidence: [no abstracts retrieved]",
                    ]
                ),
                encoding="utf-8",
            )
            continue

        prompt = falcon_subquery_review_prompt(
            config,
            parent_item,
            subquery,
            evidence_block,
            target_words=config.falcon_per_query_review_words,
        )
        write_text(
            run_dir / "prompts" / f"falcon_review_{literature_dir_name}_{item_index}_{q_idx}_{first_word}.md",
            prompt,
        )
        dry = (
            f"Query: {query_text}\n\n"
            f"This is a dry-run placeholder narrative review for the sub-query.\n"
            f"Retrieved {len(papers)} papers; full prose synthesis would appear here.\n"
        )
        try:
            review = call_deepseek(
                client,
                settings,
                prompt,
                dry_run_response=dry,
                long_response=True,
            )
        except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
            # Audit-only fallback so the file is never blank.
            audit_lines = [f"Query: {query_text}", ""]
            audit_lines.append(f"[DeepSeek review unavailable: {exc}]")
            audit_lines.append("")
            audit_lines.append("Retrieved evidence (paper list only):")
            for paper in papers:
                audit_lines.append(
                    f"  [P{paper.get('paper_index', '?')}] {paper.get('title', '')}"
                )
            review = "\n".join(audit_lines)
        path.write_text(review, encoding="utf-8")


def _first_meaningful_word(text: str) -> str:
    import re

    stopwords = {
        "the", "a", "an", "of", "for", "and", "or", "in", "on", "at",
        "to", "by", "with", "from", "as", "is", "are", "was", "were",
        "study", "studies", "research", "investigation",
    }
    for token in re.findall(r"[A-Za-z][A-Za-z0-9-]{2,}", text):
        if token.lower() not in stopwords:
            return token.lower()
    return "topic"


def _robin_short_name(full_name: str, fallback_index: int) -> str:
    """Match Robin's first-meaningful-word short name convention."""

    return _first_meaningful_word(full_name) or f"item{fallback_index}"


def write_candidate_deep_reports(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir: Path,
    candidates: list[dict[str, str]],
    *,
    output_dir_name: str = "therapeutic_candidate_detailed_hypotheses",
    literature_dir_name: str = "therapeutic_candidate_literature_reviews",
    checkpoint: Any = None,                # v2.1.3: candidate-level resume
    checkpoint_prefix: str = "",           # v2.1.3: e.g. "cycle_1.round_1.falcon_candidates"
) -> list[dict[str, Any]]:
    """Run Falcon-style deep reports for each candidate; return audit rows.

    v2.1.3: 每个 candidate 完成都 mark 到 stage_done.json（前提：传了 checkpoint
    + checkpoint_prefix）。已完成的 candidate 在 rerun 时**跳过**而不重复消耗 token。
    单 candidate 抛异常被本函数捕获，写 `_failure.txt` 占位继续下一个，不杀整阶段。
    """

    detailed_dir = run_dir / output_dir_name
    literature_dir = run_dir / literature_dir_name
    detailed_dir.mkdir(exist_ok=True)
    literature_dir.mkdir(exist_ok=True)

    top_n = config.falcon_top_candidates or config.detailed_candidate_count
    audit_all: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates[:top_n], start=1):
        name = candidate.get("candidate", f"candidate_{index}")
        short = _robin_short_name(name, index)

        # v2.1.3: candidate-level resume
        ckpt_key = f"{checkpoint_prefix}.candidate_{index:02d}" if checkpoint_prefix else ""
        existing_report = detailed_dir / f"candidate_{index:02d}_{slugify(name)}.md"
        if ckpt_key and checkpoint is not None and checkpoint.is_done(ckpt_key) and existing_report.exists():
            print(f"  ⏭  candidate {index}/{top_n} {name!r} 已完成，跳过（{ckpt_key}）")
            candidate["falcon_report"] = existing_report.read_text(encoding="utf-8")
            continue

        try:
            subqueries = _propose_subqueries(client, settings, config, candidate, config.falcon_subqueries)
            evidence_block, audit, per_subquery_evidence = _retrieve_evidence(config, subqueries)
            write_text(
                literature_dir / f"candidate_{index:02d}_{slugify(name)}_evidence.md",
                f"# Evidence retrieved for {name}\n\n"
                + json.dumps({"subqueries": subqueries, "papers": audit}, indent=2, sort_keys=True),
            )
            _write_per_query_review(
                client, settings, config, run_dir, literature_dir_name,
                candidate, per_subquery_evidence, index,
            )
            opener = f"Proposal for {name}"
            if config.falcon_sectioned_report:
                report = _generate_sectioned_report(
                    client, settings, config, candidate, evidence_block,
                    sections=CANDIDATE_REPORT_SECTIONS, opener=opener,
                    dry_topic=f"candidate {name}",
                )
            else:
                prompt = falcon_detailed_report_prompt(config, candidate, evidence_block)
                write_text(
                    run_dir / "prompts" / f"falcon_candidate_{index:02d}_{slugify(name)}.md",
                    prompt,
                )
                try:
                    report = call_deepseek(
                        client, settings, prompt,
                        dry_run_response=(
                            f"# Dry-run Falcon report: {name}\n\nGrounded evidence count: {len(audit)}\n"
                        ),
                        long_response=True,
                    )
                except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
                    report = (
                        f"# Falcon report for {name} unavailable\n\n"
                        f"DeepSeek call failed after retries: {exc}\n\n"
                        f"Evidence subqueries: {[s.get('query') for s in subqueries]}\n"
                    )
            report_with_refs = report.rstrip() + "\n" + _format_references_section(audit)
            write_text(
                detailed_dir / f"candidate_{index:02d}_{slugify(name)}.md",
                report_with_refs,
            )
            write_text(
                detailed_dir / f"therapeutic_candidate_{index}_{short}.txt",
                report_with_refs,
            )
            candidate["falcon_report"] = report_with_refs
            for row in audit:
                row["candidate_index"] = index
                row["candidate"] = name
                row["candidate_short"] = short
                audit_all.append(row)
            if ckpt_key and checkpoint is not None:
                checkpoint.mark(ckpt_key)
        except Exception as exc:  # noqa: BLE001 v2.1.3 candidate-level isolation
            import traceback as _tb
            from deepseek_robin_lite.debug_log import log_exception as _log_exc  # noqa: PLC0415
            fail_text = (
                f"# Falcon report for {name} aborted\n\n"
                f"Exception: {type(exc).__name__}: {exc}\n\n"
                f"```\n{_tb.format_exc()}\n```\n"
            )
            write_text(
                detailed_dir / f"candidate_{index:02d}_{slugify(name)}_FAILED.md",
                fail_text,
            )
            _log_exc(
                f"falcon.write_candidate_deep_reports: candidate {index} ({name!r})", exc
            )
            try:
                from deepseek_robin_lite.llm import _metrics, _metrics_lock, _persist_metrics  # noqa: PLC0415
                with _metrics_lock:
                    _metrics["failures"] = _metrics.get("failures", 0) + 1
                _persist_metrics()
            except Exception:  # noqa: BLE001
                pass
            print(f"  ❌ candidate {index}/{top_n} {name!r} 失败：{type(exc).__name__}: {exc} — 继续下一个")
    return audit_all


def write_assay_deep_reports(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir: Path,
    assays: list[dict[str, str]],
    *,
    output_dir_name: str = "experimental_assay_detailed_hypotheses",
    literature_dir_name: str = "experimental_assay_literature_reviews",
    checkpoint: Any = None,                # v2.1.3
    checkpoint_prefix: str = "",           # v2.1.3
) -> list[dict[str, Any]]:
    """Run Falcon-style deep reports for each assay; return audit rows.

    v2.1.3: 同 ``write_candidate_deep_reports`` 加 assay-level resume + 单 assay 异常隔离。
    """

    detailed_dir = run_dir / output_dir_name
    literature_dir = run_dir / literature_dir_name
    detailed_dir.mkdir(exist_ok=True)
    literature_dir.mkdir(exist_ok=True)

    top_n = config.falcon_top_assays or config.detailed_assay_count
    audit_all: list[dict[str, Any]] = []
    for index, assay in enumerate(assays[:top_n], start=1):
        name = assay.get("strategy_name", f"assay_{index}")
        short = _robin_short_name(name, index)

        ckpt_key = f"{checkpoint_prefix}.assay_{index:02d}" if checkpoint_prefix else ""
        existing_report = detailed_dir / f"assay_{index:02d}_{slugify(name)}.md"
        if ckpt_key and checkpoint is not None and checkpoint.is_done(ckpt_key) and existing_report.exists():
            print(f"  ⏭  assay {index}/{top_n} {name!r} 已完成，跳过（{ckpt_key}）")
            assay["falcon_report"] = existing_report.read_text(encoding="utf-8")
            continue

        try:
            subqueries = _propose_subqueries(client, settings, config, assay, config.falcon_subqueries)
            evidence_block, audit, per_subquery_evidence = _retrieve_evidence(config, subqueries)
            write_text(
                literature_dir / f"assay_{index:02d}_{slugify(name)}_evidence.md",
                f"# Evidence retrieved for assay {name}\n\n"
                + json.dumps({"subqueries": subqueries, "papers": audit}, indent=2, sort_keys=True),
            )
            _write_per_query_review(
                client, settings, config, run_dir, literature_dir_name,
                assay, per_subquery_evidence, index,
            )
            opener = f"Hypothesis: {name}"
            if config.falcon_sectioned_report:
                report = _generate_sectioned_report(
                    client, settings, config, assay, evidence_block,
                    sections=ASSAY_REPORT_SECTIONS, opener=opener,
                    dry_topic=f"assay {name}",
                )
            else:
                prompt = falcon_assay_detailed_prompt(config, assay, evidence_block)
                write_text(
                    run_dir / "prompts" / f"falcon_assay_{index:02d}_{slugify(name)}.md",
                    prompt,
                )
                try:
                    report = call_deepseek(
                        client, settings, prompt,
                        dry_run_response=f"# Dry-run Falcon assay report: {name}\n",
                        long_response=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    report = (
                        f"# Falcon assay report for {name} unavailable\n\n"
                        f"DeepSeek call failed after retries: {exc}\n"
                    )
            report_with_refs = report.rstrip() + "\n" + _format_references_section(audit)
            write_text(
                detailed_dir / f"assay_{index:02d}_{slugify(name)}.md",
                report_with_refs,
            )
            write_text(
                detailed_dir / f"assay_hypothesis_{index}_{short}.txt",
                report_with_refs,
            )
            assay["falcon_report"] = report_with_refs
            for row in audit:
                row["assay_index"] = index
                row["assay"] = name
                row["assay_short"] = short
                audit_all.append(row)
            if ckpt_key and checkpoint is not None:
                checkpoint.mark(ckpt_key)
        except Exception as exc:  # noqa: BLE001 v2.1.3 assay-level isolation
            import traceback as _tb
            from deepseek_robin_lite.debug_log import log_exception as _log_exc  # noqa: PLC0415
            fail_text = (
                f"# Falcon assay report for {name} aborted\n\n"
                f"Exception: {type(exc).__name__}: {exc}\n\n"
                f"```\n{_tb.format_exc()}\n```\n"
            )
            write_text(
                detailed_dir / f"assay_{index:02d}_{slugify(name)}_FAILED.md",
                fail_text,
            )
            _log_exc(
                f"falcon.write_assay_deep_reports: assay {index} ({name!r})", exc
            )
            try:
                from deepseek_robin_lite.llm import _metrics, _metrics_lock, _persist_metrics  # noqa: PLC0415
                with _metrics_lock:
                    _metrics["failures"] = _metrics.get("failures", 0) + 1
                _persist_metrics()
            except Exception:  # noqa: BLE001
                pass
            print(f"  ❌ assay {index}/{top_n} {name!r} 失败：{type(exc).__name__}: {exc} — 继续下一个")
    return audit_all
