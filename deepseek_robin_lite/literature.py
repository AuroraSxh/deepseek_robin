"""Real-literature (Round 1 abstracts + Round 2 fulltext) review stage."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from openai import OpenAI

from deepseek_robin_lite.citation_audit import _check_rows, _filter
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.doi import DOIRecord, write_aggregate_reports
from deepseek_robin_lite.literature_sources import (
    Paper,
    fetch_fulltext,
    rerank_papers,
    search_abstracts,
)
from deepseek_robin_lite.llm import call_deepseek, call_deepseek_many, discard_cached_response
from deepseek_robin_lite.prompts import (
    grounded_literature_review_prompt,
    literature_strategy_prompt,
)
from deepseek_robin_lite.utils import slugify, write_text

if TYPE_CHECKING:
    from deepseek_robin_lite.evidence import EvidenceStore


_LOCAL_TAG = re.compile(r"\[\s*P(\d+)\s*\]", re.I)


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
        if index > len(templates):
            query_text += f" (dry-run {index})"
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


def _parse_queries(text: str, limit: int) -> list[dict[str, str]]:
    # A repaired, truncated plan could issue a different public search.
    stripped = text.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped[:-3], flags=re.I)
    payload = json.loads(stripped)
    if not isinstance(payload, dict) or not isinstance(payload.get("queries"), list):
        raise ValueError("Literature strategy response must contain a queries array")
    queries: list[dict[str, str]] = []
    seen = set()
    for item in payload["queries"]:
        if not isinstance(item, dict) or not isinstance(item.get("query"), str):
            continue
        query = " ".join(item["query"].split())
        if not query or query.casefold() in seen:
            continue
        seen.add(query.casefold())
        entry = {"query": query}
        for key in ("why_it_matters", "expected_evidence_type", "ranking_impact"):
            if isinstance(item.get(key), str):
                entry[key] = item[key].strip()
        queries.append(entry)
        if len(queries) == limit:
            break
    if not queries:
        raise ValueError("No usable literature queries in model response")
    return queries


def _paper_block(row: dict, abstract: str, fulltext: str, budget: int) -> str:
    """Reserve room for the evidence itself, including when titles are long."""
    header = f"[P{row['paper_index']}] {row['title'][:budget // 4]}\n  Source tier: {row['tier']}\n"
    for key in ("pmid", "doi"):
        if row.get(key) and len(header) + len(row[key]) < budget // 2:
            header += f"  {key.upper()}: {row[key]}\n"
    text = ""
    if abstract:
        size = (budget - len(header)) // (2 if fulltext else 1)
        text = ("Abstract:\n" + abstract)[:size]
    if fulltext:
        text += "\nFull-text excerpt:\n" + fulltext
    row["evidence_text"] = text[:budget - len(header)]
    return header + row["evidence_text"]


def _retrieve(
    config: RobinLiteConfiguration,
    query: str,
    index: int,
    stem: str,
    directory: Path,
) -> tuple[list[Paper], list[Paper], list[dict], str, list[dict]]:
    """Keep raw retrieval separate from the bounded, checked evidence in the prompt."""
    papers = search_abstracts(
        query,
        limit=config.literature_round1_limit,
        cache_dir=config.literature_cache_dir,
        email=config.literature_email,
        use_pubmed=config.literature_use_pubmed,
        use_crossref=config.literature_use_crossref,
        use_semantic_scholar=config.literature_use_semantic_scholar,
    )
    # Keep a metadata-only hit from displacing usable abstracts when full-text
    # enrichment is disabled. Preserve retrieval order for the raw snapshot.
    ranked = rerank_papers(query, papers, top_k=len(papers))
    ranked.sort(key=lambda p: bool(
        p.integrity_flags or not p.title.strip() or not (p.pmid or p.doi)
        or (not config.use_fulltext_round2 and not p.abstract.strip())
    ))
    top = ranked[:config.literature_round2_topk]
    write_text(directory / "abstracts" / f"{stem}.json", json.dumps(
        [paper.to_dict() for paper in papers], ensure_ascii=False, indent=2,
    ))

    rows, texts = [], {}
    for number, paper in enumerate(top, 1):
        abstract, fulltext = paper.abstract.strip(), ""
        tier = "abstract_only" if abstract else "metadata_only"
        if config.use_fulltext_round2 and not paper.integrity_flags:
            result = fetch_fulltext(
                paper, cache_dir=config.literature_cache_dir, email=config.literature_email,
                max_chars=config.fulltext_max_chars,
            )
            if result.tier not in {"abstract_only", "metadata_only"} and result.text.strip():
                fulltext, tier = result.text.strip(), result.tier
                write_text(
                    directory / "fulltext_excerpts" / f"{stem}_p{number:02d}.txt",
                    f"# Source tier: {tier}\n# PMID={paper.pmid} DOI={paper.doi}\n\n{fulltext}",
                )
        texts[number] = (abstract, fulltext)
        rows.append({
            "query_index": index, "paper_index": number, "title": paper.title.strip(),
            "pmid": paper.pmid, "pmcid": paper.pmcid, "doi": paper.doi,
            "year": paper.year, "journal": paper.journal, "tier": tier,
            "source_tier": paper.source_tier, "sources": paper.sources,
            "integrity_flags": paper.integrity_flags,
        })

    checked, decisions = _check_rows(rows, directory / "citation_audit", config)
    limit = config.literature_context_chars
    included = checked[:limit // 300]
    budget = limit // max(len(included), 1) - 2
    blocks = [_paper_block(row, *texts[row["paper_index"]], budget) for row in included]
    selected = {row["paper_index"] for row in included}
    for row, decision in zip(rows, decisions, strict=True):
        decision.update(row, included=row["paper_index"] in selected)
        if row["pmid"]:
            decision["pubmed_url"] = f"https://pubmed.ncbi.nlm.nih.gov/{row['pmid']}/"
        if not decision["included"] and decision["status"] != "excluded":
            decision["reason"] = "context budget"
        if decision["status"] == "pubmed_only":
            decision["reason"] = decision["crossref"]["error"]
    return papers, top, included, "\n\n".join(blocks), decisions


def _write_source_audit(directory: Path, registry: list[dict], decisions: list[dict]) -> None:
    write_text(directory / "source_registry.json", json.dumps(registry, ensure_ascii=False, indent=2))
    records: dict[str, DOIRecord] = {}
    with (directory / "source_tier_audit.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "query_index", "paper_index", "pmid", "pmcid", "doi", "title", "journal", "year",
            "source_tier", "sources", "tier", "integrity_flags", "included", "status", "reason",
            "pubmed_url",
        ], extrasaction="ignore")
        writer.writeheader()
        for decision in decisions:
            writer.writerow(decision)
            if "crossref" in decision:
                record = DOIRecord(**decision["crossref"])
                # A title mismatch applies to a single retrieval, not another query's match.
                if record.valid or record.doi not in records:
                    records[record.doi] = record
    write_aggregate_reports(directory, list(records.values()))


def _compact_sources(rows: list[dict], cited: set[str], budget: int) -> str:
    """Prioritize cited records; never cut through a source label or identifier."""
    lines = []
    for row in sorted(rows, key=lambda row: f"P{row['paper_index']}" not in cited):
        label = f"[Q{row['query_index']}:P{row['paper_index']}]"
        identifier = f"DOI:{row['doi']}" if row["doi"] else f"PMID:{row['pmid']}"
        prefix = f"{label} {identifier} "
        if len(prefix) >= budget:
            continue
        title = " ".join(row["title"].split())[:min(120, budget - len(prefix) - 1)]
        lines.append(prefix + title)
        budget -= len(lines[-1]) + 1
    return "\n".join(lines)


def _compact_review(review: str, budget: int) -> str:
    if len(review) <= budget:
        return review
    # Select complete cited sentences before uncited introductions, then
    # restore their original order. Avoid clipping identifiers mid-string.
    heading, _, body = review.partition("\n")
    remaining = budget - len(heading) - len("\n[...]")
    if remaining < 1:
        return "[...]"[:budget]
    sentences = re.split(r"\n+|(?<=[.!?])\s+|(?<=[。！？])", body)
    selected = {}
    for index in sorted(range(len(sentences)), key=lambda i: not re.search(
        r"\[Q\d+:P\d+\]|\b(?:PMID|PMC\d+)|10\.\d{4,9}/", sentences[i], re.I,
    )):
        sentence = sentences[index].strip()
        if sentence and len(sentence) + 1 <= remaining:
            selected[index] = sentence
            remaining -= len(sentence) + 1
    return "\n".join([heading, *(selected[i] for i in sorted(selected)), "[...]"])


def generate_literature_reviews(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir: Path,
    evidence_store: "EvidenceStore | None" = None,
) -> dict[str, object]:
    directory = run_dir / "literature_strategy"
    audit_dir = directory / "citation_audit"
    config.literature_source_context = config.literature_review_context = ""
    _set_evidence(config, evidence_store, f"literature strategy {config.question_goal}")
    prompt = literature_strategy_prompt(config)
    write_text(run_dir / "prompts" / "literature_strategy.md", prompt)
    raw = _dry_query_json(config) if settings.dry_run else call_deepseek(client, settings, prompt)
    try:
        queries = _parse_queries(raw, config.literature_query_count)
    except ValueError:
        discard_cached_response(settings, prompt, raw)
        raise
    write_text(directory / "query_plan_raw.json", raw)
    query_lines = ["# Literature Query Plan", ""]
    for index, query in enumerate(queries, start=1):
        query_lines.extend([
            f"## Query {index}", "",
            f"- Query: {query['query']}",
            f"- Why it matters: {query.get('why_it_matters', '')}",
            f"- Expected evidence type: {query.get('expected_evidence_type', '')}",
            f"- Ranking impact: {query.get('ranking_impact', '')}", "",
        ])
    query_plan = "\n".join(query_lines)
    write_text(directory / "query_plan.md", query_plan)

    per_query_papers, per_query_topk = {}, {}
    registry, decisions, pending = [], [], []
    reviews, sources = {}, {}
    for index, query in enumerate(queries, 1):
        query_text = query["query"]
        stem = f"query_{index:02d}_{slugify(query_text)}"
        path = directory / "pseudo_reviews" / f"{stem}.md"
        if settings.dry_run:
            per_query_papers[index], per_query_topk[index] = [], []
            reviews[index] = f"# Dry-run review {index}\n\nLiterature retrieval disabled.\n"
            write_text(path, reviews[index])
            continue
        papers, top, rows, evidence, audit = _retrieve(config, query_text, index, stem, directory)
        per_query_papers[index], per_query_topk[index] = papers, top
        decisions.extend(audit)
        if not rows:
            reviews[index] = f"No usable evidence retrieved for query {index}; review skipped."
            write_text(path, reviews[index])
            continue
        registry.extend({
            **{key: value for key, value in row.items() if key != "evidence_text"},
            "label": f"Q{index}:P{row['paper_index']}",
        } for row in rows)
        _set_evidence(config, evidence_store, query_text)
        prompt = grounded_literature_review_prompt(config, query, evidence)
        write_text(run_dir / "prompts" / f"literature_review_{index:02d}_{slugify(query_text)}.md", prompt)
        pending.append((index, path, rows, prompt))

    _write_source_audit(directory, registry, decisions)
    if not settings.dry_run and not pending:
        raise RuntimeError("No usable literature evidence; check source_tier_audit.csv and retrieval logs")

    # Retain progress from successful calls, even when a peer in this batch fails.
    batch_size = settings.max_concurrent_requests
    failures = []
    for start in range(0, len(pending), batch_size):
        batch = pending[start:start + batch_size]
        generated = call_deepseek_many(client, settings, [entry[3] for entry in batch])
        for (index, path, rows, prompt), text in zip(batch, generated, strict=True):
            if not text.strip() or text.lstrip().startswith("[DeepSeek failure]"):
                discard_cached_response(settings, prompt, text)
                failures.append(str(index))
                continue
            scope = f"query_{index:02d}"
            review = _filter(text, rows, scope, audit_dir)
            audit = json.loads((audit_dir / f"{scope}.json").read_text(encoding="utf-8"))
            cited = {item["label"] for item in audit["citations"]}
            if not cited:
                discard_cached_response(settings, prompt, text)
                reviews[index] = f"No traceable citations for query {index}; draft excluded."
                write_text(path, f"> {reviews[index]}\n\n{review}")
                continue
            write_text(path, review)
            reviews[index] = _LOCAL_TAG.sub(lambda m: f"[Q{index}:P{m[1]}]", review)
            sources[index] = _compact_sources(rows, cited, config.literature_context_chars // len(pending))
        if failures:
            raise RuntimeError("Literature review generation failed for queries " + ", ".join(failures))

    if not settings.dry_run and not sources:
        raise RuntimeError("No literature reviews contained traceable citations")

    ordered = [reviews[i] for i in range(1, len(queries) + 1)]
    sections = [f"## Review Q{index}\n\n{review}" for index, review in enumerate(ordered, 1)]
    context = "\n\n".join(sections)
    write_text(directory / "pseudo_literature_review_context.md", context)
    budget = config.literature_context_chars // len(queries) - 2
    config.literature_review_context = "\n\n".join(
        _compact_review(section, max(0, budget)) for section in sections
    )[:config.literature_context_chars]
    config.literature_source_context = "\n".join(sources.values())[:config.literature_context_chars]
    return {
        "queries": queries, "query_plan": query_plan,
        "reviews": ordered, "context": context,
        "papers_by_query": per_query_papers, "topk_by_query": per_query_topk,
    }
