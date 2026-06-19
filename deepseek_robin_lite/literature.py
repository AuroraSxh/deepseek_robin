"""Real-literature (Round 1 abstracts + Round 2 fulltext) review stage."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import asdict
from typing import TYPE_CHECKING

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.doi import (
    DOIRecord,
    DOIValidator,
    clean_doi,
    extract_dois,
    format_doi_markdown,
    format_source_table,
    write_aggregate_reports,
)
from deepseek_robin_lite.literature_sources import (
    Paper,
    fetch_fulltext,
    rerank_papers,
    search_abstracts,
)
from deepseek_robin_lite.llm import call_deepseek, call_deepseek_many
from deepseek_robin_lite.prompts import (
    grounded_literature_review_prompt,
    literature_strategy_prompt,
)
from deepseek_robin_lite.utils import extract_json_payload, read_cached, slugify, write_text

if TYPE_CHECKING:
    from deepseek_robin_lite.evidence import EvidenceStore


PMID_PATTERN = re.compile(r"\bPMID[:\s]*([0-9]{4,9})\b", re.IGNORECASE)


def _set_evidence(config: RobinLiteConfiguration, evidence_store: "EvidenceStore | None", query: str) -> None:
    if evidence_store and config.use_local_evidence:
        config.evidence_context = evidence_store.format_context(query, config.evidence_top_k)


def _dry_query_json(config: RobinLiteConfiguration) -> str:
    goal = _ascii_query(config.question_goal)
    disease = _ascii_query(config.disease_name) or goal
    candidate_goal = _ascii_query(config.candidate_generation_goal) or goal
    templates = [
        f"{disease} mechanism {candidate_goal}",
        f"{disease} experimental assay validation {candidate_goal}",
        f"{goal} omics perturbation pathway",
        f"{goal} therapeutic candidate hypothesis",
        f"{disease} cell model functional readout",
        f"{goal} confounder alternative mechanism",
    ]
    queries = []
    for index in range(1, config.literature_query_count + 1):
        query_text = templates[(index - 1) % len(templates)]
        queries.append(
            {
                "query": query_text,
                "why_it_matters": "Dry-run query generated from the configured research goal.",
                "expected_evidence_type": "mechanistic",
                "ranking_impact": "Dry-run ranking impact.",
            }
        )
    return json.dumps({"queries": queries})


def _ascii_query(text: str) -> str:
    terms = re.findall(r"[A-Za-z][A-Za-z0-9-]{1,}", text)
    compact: list[str] = []
    seen: set[str] = set()
    for term in terms:
        key = term.lower()
        if key in seen:
            continue
        seen.add(key)
        compact.append(term)
    return " ".join(compact[:16])


def _parse_queries(text: str) -> list[dict[str, str]]:
    payload = extract_json_payload(text)
    if not isinstance(payload, dict) or not isinstance(payload.get("queries"), list):
        raise ValueError("Literature strategy response must contain a queries array")
    queries: list[dict[str, str]] = []
    for item in payload["queries"]:
        if not isinstance(item, dict):
            continue
        query = {str(key): str(value) for key, value in item.items()}
        if query.get("query"):
            queries.append(query)
    if not queries:
        raise ValueError("No literature queries parsed from DeepSeek response")
    return queries


def _format_paper_block(index: int, paper: Paper, *, fulltext_excerpt: str = "", tier: str = "abstract") -> str:
    lines = [
        f"[P{index}] {paper.title or '(no title)'}",
        f"  Source tier: {tier}",
    ]
    if paper.pmid:
        lines.append(f"  PMID: {paper.pmid} (https://pubmed.ncbi.nlm.nih.gov/{paper.pmid}/)")
    if paper.doi:
        lines.append(f"  DOI: {paper.doi} (https://doi.org/{paper.doi})")
    if paper.pmcid:
        lines.append(f"  PMCID: {paper.pmcid}")
    if paper.journal or paper.year:
        lines.append(f"  Venue: {paper.journal} ({paper.year})")
    if paper.authors:
        lines.append("  Authors: " + ", ".join(paper.authors[:6]))
    abstract = paper.abstract.strip() or "[no abstract retrieved]"
    lines.append("  Abstract:")
    lines.append("    " + abstract.replace("\n", "\n    "))
    if fulltext_excerpt:
        lines.append("  Full-text excerpt:")
        lines.append("    " + fulltext_excerpt.replace("\n", "\n    "))
    return "\n".join(lines)


def _drop_unverified_citations(text: str, allowed_pmids: set[str], allowed_dois: set[str]) -> tuple[str, list[str]]:
    """Strip PMID/DOI references that are not in the provided allow-lists.

    Returns (sanitized_text, list_of_dropped_identifiers).
    """

    dropped: list[str] = []

    def strip_pmid(match: re.Match[str]) -> str:
        pmid = match.group(1)
        if pmid in allowed_pmids:
            return match.group(0)
        dropped.append(f"PMID:{pmid}")
        return "[unverified PMID removed]"

    sanitized = PMID_PATTERN.sub(strip_pmid, text)

    for doi in extract_dois(sanitized):
        cleaned = clean_doi(doi).lower()
        if cleaned and cleaned not in {d.lower() for d in allowed_dois}:
            dropped.append(f"DOI:{cleaned}")
            sanitized = sanitized.replace(doi, "[unverified DOI removed]")

    return sanitized, dropped


def _audit_csv_row(paper: Paper, tier: str, query_index: int) -> dict[str, str]:
    return {
        "query_index": str(query_index),
        "pmid": paper.pmid,
        "pmcid": paper.pmcid,
        "doi": paper.doi,
        "title": paper.title.replace("\n", " "),
        "journal": paper.journal,
        "year": paper.year,
        "source_tier": tier,
        "pubmed_url": paper.pubmed_url,
    }


def generate_literature_reviews(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir,
    evidence_store: "EvidenceStore | None" = None,
) -> dict[str, object]:
    _set_evidence(config, evidence_store, f"literature strategy {config.question_goal}")
    prompt = literature_strategy_prompt(config)
    raw_path = run_dir / "literature_strategy" / "query_plan_raw.json"
    summary_path = run_dir / "literature_strategy" / "query_plan.md"
    write_text(run_dir / "prompts" / "literature_strategy.md", prompt)

    text = read_cached(raw_path, config.resume_existing)
    if text is None:
        try:
            text = call_deepseek(client, settings, prompt, dry_run_response=_dry_query_json(config))
        except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
            text = _dry_query_json(config)
            write_text(run_dir / "literature_strategy" / "literature_strategy_failure.txt", str(exc))
        write_text(raw_path, text)
    queries = _parse_queries(text)

    query_lines = ["# Literature Query Plan", ""]
    for index, query in enumerate(queries, start=1):
        query_lines.extend(
            [
                f"## Query {index}",
                "",
                f"- Query: {query.get('query', '')}",
                f"- Why it matters: {query.get('why_it_matters', '')}",
                f"- Expected evidence type: {query.get('expected_evidence_type', '')}",
                f"- Ranking impact: {query.get('ranking_impact', '')}",
                "",
            ]
        )
    write_text(summary_path, "\n".join(query_lines))

    review_dir = run_dir / "literature_strategy" / "pseudo_reviews"
    review_dir.mkdir(exist_ok=True)
    doi_dir = run_dir / "literature_strategy" / "doi_validation"
    doi_dir.mkdir(exist_ok=True)
    abstracts_dir = run_dir / "literature_strategy" / "abstracts"
    abstracts_dir.mkdir(exist_ok=True)
    fulltext_dir = run_dir / "literature_strategy" / "fulltext_excerpts"
    fulltext_dir.mkdir(exist_ok=True)

    doi_validator = (
        DOIValidator(
            cache_path=doi_dir / "crossref_cache.json",
            timeout=config.doi_validation_timeout,
        )
        if config.validate_dois
        else None
    )

    reviews: list[str] = []
    all_doi_records: list[DOIRecord] = []
    pending_prompts: list[str] = []
    pending_dry: list[str] = []
    pending_paths: list = []
    pending_papers: list[list[Paper]] = []
    pending_query_indices: list[int] = []

    audit_rows: list[dict[str, str]] = []
    per_query_papers: dict[int, list[Paper]] = {}
    per_query_topk: dict[int, list[Paper]] = {}

    for index, query in enumerate(queries, start=1):
        query_text = query.get("query", "")
        _set_evidence(config, evidence_store, query_text)

        papers = search_abstracts(
            query_text,
            limit=config.literature_round1_limit,
            cache_dir=config.literature_cache_dir,
            email=config.literature_email,
            use_pubmed=config.literature_use_pubmed,
            use_crossref=config.literature_use_crossref,
            use_semantic_scholar=config.literature_use_semantic_scholar,
        )
        per_query_papers[index] = papers

        # Persist round 1 abstracts (provenance).
        write_text(
            abstracts_dir / f"query_{index:02d}_{slugify(query_text)}.json",
            json.dumps([paper.to_dict() for paper in papers], indent=2, sort_keys=True),
        )

        # Pick top-K for Round 2 fulltext enrichment.
        top_papers = rerank_papers(query_text, papers, top_k=max(1, config.literature_round2_topk))
        per_query_topk[index] = top_papers

        # Round 2 fulltext fetch (optional). Full text stays in cache + LLM context only.
        paper_excerpts: list[tuple[Paper, str, str]] = []
        for paper in top_papers:
            tier = "abstract_only"
            excerpt = ""
            if config.use_fulltext_round2:
                result = fetch_fulltext(
                    paper,
                    cache_dir=config.literature_cache_dir,
                    email=config.literature_email,
                    max_chars=config.fulltext_max_chars,
                )
                excerpt = result.text
                tier = result.tier
                if excerpt and tier != "abstract_only":
                    write_text(
                        fulltext_dir / f"query_{index:02d}_{slugify(query_text)}_p{top_papers.index(paper) + 1:02d}.txt",
                        f"# Full-text source tier: {tier}\n\n"
                        f"# Paper: PMID={paper.pmid} DOI={paper.doi}\n\n{excerpt}",
                    )
            paper_excerpts.append((paper, excerpt, tier))
            audit_rows.append(_audit_csv_row(paper, tier, index))

        # Build a grounded prompt that only references the supplied papers.
        evidence_blocks: list[str] = []
        for paper_index, (paper, excerpt, tier) in enumerate(paper_excerpts, start=1):
            evidence_blocks.append(
                _format_paper_block(paper_index, paper, fulltext_excerpt=excerpt, tier=tier)
            )
        evidence_text = "\n\n".join(evidence_blocks) if evidence_blocks else "[No real abstracts retrieved.]"

        review_prompt = grounded_literature_review_prompt(config, query, evidence_text)
        write_text(
            run_dir / "prompts" / f"literature_review_{index:02d}_{slugify(query_text)}.md",
            review_prompt,
        )
        review_path = review_dir / f"query_{index:02d}_{slugify(query_text)}.md"
        review_text = read_cached(review_path, config.resume_existing)
        if review_text is not None:
            reviews.append(review_text)
            continue
        pending_prompts.append(review_prompt)
        pending_dry.append(
            f"# Dry-run grounded review {index}\n\n"
            f"Query: {query_text}\n\n"
            f"Top abstracts: {[p.title for p, _, _ in paper_excerpts]}\n"
        )
        pending_paths.append(review_path)
        pending_papers.append([paper for paper, _, _ in paper_excerpts])
        pending_query_indices.append(index)

    generated_reviews = call_deepseek_many(client, settings, pending_prompts, pending_dry)
    for path, papers_for_query, review_text in zip(
        pending_paths, pending_papers, generated_reviews, strict=True
    ):
        allowed_pmids = {paper.pmid for paper in papers_for_query if paper.pmid}
        allowed_dois = {paper.doi for paper in papers_for_query if paper.doi}
        sanitized, dropped = _drop_unverified_citations(review_text, allowed_pmids, allowed_dois)
        if dropped:
            sanitized += "\n\n<!-- removed unverified citations: " + ", ".join(dropped) + " -->\n"
        write_text(path, sanitized)
        reviews.append(sanitized)
        if doi_validator:
            records = doi_validator.validate_many(extract_dois(sanitized))
            all_doi_records.extend(records)

    # Audit CSV for source-tier provenance.
    audit_csv_path = run_dir / "literature_strategy" / "source_tier_audit.csv"
    if audit_rows:
        with audit_csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=[
                    "query_index",
                    "pmid",
                    "pmcid",
                    "doi",
                    "title",
                    "journal",
                    "year",
                    "source_tier",
                    "pubmed_url",
                ],
            )
            writer.writeheader()
            writer.writerows(audit_rows)

    if doi_validator:
        write_aggregate_reports(run_dir / "literature_strategy", all_doi_records)

    context = "\n\n".join(
        [
            "The following reviews were synthesized ONLY from real PubMed/Crossref/Semantic "
            "Scholar abstracts (and, when available, open-access full-text excerpts). All "
            "PMID/DOI citations have been verified against the retrieved abstracts; any "
            "unverified identifiers were stripped before this context was written.",
            "",
            *[f"## Grounded review {index}\n\n{review}" for index, review in enumerate(reviews, start=1)],
        ]
    )
    write_text(run_dir / "literature_strategy" / "pseudo_literature_review_context.md", context)
    config.literature_review_context = context

    # Provide a compact verified-source table to downstream stages.
    verified_records = [record for record in all_doi_records if record.valid]
    if verified_records:
        config.literature_source_context = format_source_table(verified_records)

    return {
        "queries": queries,
        "query_plan": "\n".join(query_lines),
        "reviews": reviews,
        "context": context,
        "papers_by_query": per_query_papers,
        "topk_by_query": per_query_topk,
    }
