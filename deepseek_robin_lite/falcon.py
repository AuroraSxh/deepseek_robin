"""Falcon reports with scoped evidence, citation audits and per-item resume."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from openai import OpenAI

from deepseek_robin_lite.citation_audit import _check_rows, audit_text
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.debug_log import log_warning
from deepseek_robin_lite.literature import _paper_block
from deepseek_robin_lite.literature_sources import (
    Paper,
    fetch_fulltext,
    merge_papers,
    paper_keys,
    rerank_papers,
    search_abstracts,
)
from deepseek_robin_lite.llm import call_deepseek, discard_cached_response, parse_json_strict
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
    if n_subqueries <= 0:
        return []
    if settings.dry_run:
        return [{"query": f"Dry-run query {i + 1}"} for i in range(n_subqueries)]
    prompt = falcon_subquery_prompt(config, item, n_subqueries)
    response = call_deepseek(client, settings, prompt)
    payload = parse_json_strict(response)
    entries = payload.get("subqueries") if isinstance(payload, dict) else None
    queries = []
    seen = set()
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("query"), str):
            continue
        query = " ".join(entry["query"].split())
        if not query or query.casefold() in seen:
            continue
        seen.add(query.casefold())
        queries.append({**entry, "query": query})
        if len(queries) >= n_subqueries:
            break
    if not queries:
        discard_cached_response(settings, prompt, response)
        raise ValueError("Falcon response did not include any usable subqueries")
    return queries


def _retrieve_evidence(
    config: RobinLiteConfiguration,
    subqueries: list[dict[str, str]],
    *,
    audit_dir: Path,
) -> tuple[list[dict], list[dict], dict[int, str]]:
    """Collect one record per work, preserving all source subqueries."""
    top_k = config.falcon_per_subquery_top_k
    selected: list[Paper] = []
    query_keys = []
    for entry in subqueries:
        query = entry["query"]
        papers = search_abstracts(
            query, limit=max(top_k * 4, 12), cache_dir=config.literature_cache_dir,
            email=config.literature_email, use_pubmed=config.literature_use_pubmed,
            use_crossref=config.literature_use_crossref,
            use_semantic_scholar=config.literature_use_semantic_scholar,
        )
        ranked = rerank_papers(query, papers, top_k=len(papers))
        ranked.sort(key=lambda p: bool(
            p.integrity_flags or not p.title.strip() or not (p.pmid or p.doi)
            or (not config.use_fulltext_round2 and not p.abstract.strip())
        ))
        top = ranked[:top_k]
        selected.extend(top)
        query_keys.append(set().union(*(paper_keys(paper) for paper in top)))

    audit = []
    texts = {}
    for index, paper in enumerate(merge_papers(selected), 1):
        keys = paper_keys(paper)
        query_ids = [i for i, ids in enumerate(query_keys, 1) if keys.intersection(ids)]
        first = subqueries[query_ids[0] - 1]
        abstract = paper.abstract.strip()
        tier = "abstract_only" if abstract else "metadata_only"
        fulltext = ""
        if config.use_fulltext_round2 and not paper.integrity_flags:
            result = fetch_fulltext(
                paper, cache_dir=config.literature_cache_dir, email=config.literature_email,
                max_chars=config.fulltext_max_chars,
            )
            if result.tier not in {"abstract_only", "metadata_only"} and result.text.strip():
                tier, fulltext = result.tier, result.text.strip()
        texts[index] = (abstract, fulltext)
        audit.append({
            "paper_index": index, "query_indices": query_ids,
            "subquery": first["query"], "facet": first.get("facet", ""),
            "subqueries": [subqueries[i - 1]["query"] for i in query_ids],
            "pmid": paper.pmid, "pmcid": paper.pmcid, "doi": paper.doi,
            "title": paper.title.strip(), "journal": paper.journal, "year": paper.year,
            "authors": paper.authors, "url": paper.pubmed_url, "tier": tier,
            "sources": paper.sources, "source_tier": paper.source_tier,
            "integrity_flags": paper.integrity_flags,
        })

    # Keep the raw record for inspection, not in the model's citation allow-list.
    usable, decisions = _check_rows(audit, audit_dir, config)
    limit = config.literature_context_chars
    included = usable[:limit // 300]
    budget = limit // max(len(included), 1) - 2
    blocks = {}
    for row in included:
        index = row["paper_index"]
        blocks[index] = _paper_block(row, *texts[index], budget)
    for row, decision in zip(audit, decisions, strict=True):
        row.update(status=decision["status"], included=row["paper_index"] in blocks)
        if decision["status"] == "excluded":
            row["reason"] = decision["reason"]
        elif not row["included"]:
            row["reason"] = "context budget"
        elif decision["status"] == "pubmed_only":
            row["reason"] = decision["crossref"]["error"]
    return audit, included, blocks


def _strip_bibliography(text: str) -> str:
    # Strip each section separately so a generated bibliography cannot hide later sections.
    return re.split(
        r"(?im)^\s*(?:#+\s*)?\**(?:references|bibliography|参考文献)[:：]?\**\s*$",
        text, maxsplit=1,
    )[0].strip()


def _generate_sectioned_report(
    client: OpenAI,
    settings: DeepSeekSettings,
    config: RobinLiteConfiguration,
    item: dict[str, str],
    evidence_block: str,
    *,
    sections: list[tuple[str, str]],
    opener: str,
) -> tuple[str, list[tuple[str, str]]]:
    prior_sections = []
    drafts = []
    parts = [opener]
    for title, brief in sections:
        prompt = falcon_section_prompt(
            config, item, evidence_block, title, brief, prior_sections,
            opener if not prior_sections else "",
        )
        section = call_deepseek(client, settings, prompt, long_response=True)
        body = _strip_bibliography(section).removeprefix(f"## {title}").strip()
        if not body:
            discard_cached_response(settings, prompt, section)
            raise ValueError(f"Empty Falcon section: {title}")
        drafts.append((prompt, section))
        parts.append(f"## {title}\n\n{body}")
        prior_sections.append((title, body))
    return "\n\n".join(parts), drafts


def _format_references_section(rows: list[dict]) -> str:
    lines = ["", "## References", ""]
    for row in rows:
        authors = row.get("authors") or []
        parts = [
            ", ".join(authors[:4]) + (" et al." if len(authors) > 4 else ""),
            f"({row['year']})" if row.get("year") else "",
            row["title"], row.get("journal"),
        ]
        if row.get("doi"):
            parts.append(f"DOI: {row['doi']}")
        if row.get("pmid"):
            parts.append(f"PMID: {row['pmid']}")
        if row.get("url"):
            parts.append(row["url"])
        lines.append(f"- [P{row['paper_index']}] " + ". ".join(filter(None, parts)))
    return "\n".join(lines) + "\n"


def _audit_report(
    text: str, rows: list[dict], scope: str, audit_dir: Path, config: RobinLiteConfiguration,
    settings: DeepSeekSettings, drafts: list[tuple[str, str]],
) -> tuple[str, bool]:
    body = _strip_bibliography(text)
    if not body:
        for prompt, draft in drafts:
            discard_cached_response(settings, prompt, draft)
        raise ValueError("Empty Falcon response")
    body = audit_text(body, rows, scope=scope, audit_dir=audit_dir, config=config)
    audit = json.loads((audit_dir / f"{scope}.json").read_text(encoding="utf-8"))
    cited = {citation["label"] for citation in audit["citations"]}
    references = [row for row in audit["rows"] if f"P{row['paper_index']}" in cited]
    if not references:
        for prompt, draft in drafts:
            discard_cached_response(settings, prompt, draft)
        return "[No traceable citation; manual review required.]\n\n" + body, False
    return body.rstrip() + "\n" + _format_references_section(references), True


def _first_meaningful_word(text: str) -> str:
    stopwords = {
        "the", "a", "an", "of", "for", "and", "or", "in", "on", "at",
        "to", "by", "with", "from", "as", "is", "are", "was", "were",
        "study", "studies", "research", "investigation",
    }
    for token in re.findall(r"[A-Za-z][A-Za-z0-9-]{2,}", text):
        if token.lower() not in stopwords:
            return token.lower()[:40]
    return "topic"


def _review_queries(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    item: dict,
    index: int,
    queries: list[dict],
    included: list[dict],
    blocks: dict[int, str],
    literature_dir: Path,
    audit_dir: Path,
) -> bool:
    complete = True
    for q_idx, query in enumerate(queries, 1):
        word = _first_meaningful_word(query["query"])
        path = literature_dir / f"query_{index}_{q_idx}_{word}.txt"
        rows = [row for row in included if q_idx in row["query_indices"]]
        if not rows:
            note = "Dry-run: retrieval skipped." if settings.dry_run else "No usable retrieved evidence."
            write_text(path, f"Query: {query['query']}\n\n[{note}]\n")
            continue
        evidence = "\n\n".join(blocks[row["paper_index"]] for row in rows)
        prompt = falcon_subquery_review_prompt(
            config, item, query, evidence, target_words=config.falcon_per_query_review_words,
        )
        scope = f"{literature_dir.name}_{index:02d}_query_{q_idx:02d}"
        write_text(literature_dir.parent / "prompts" / f"falcon_review_{scope}.md", prompt)
        draft = call_deepseek(client, settings, prompt, long_response=True)
        review, cited = _audit_report(draft, rows, scope, audit_dir, config, settings, [(prompt, draft)])
        write_text(path, review)
        complete &= cited
    return complete


def _resume_item(
    path: Path, evidence_path: Path, audit_dir: Path, signature: str,
) -> tuple[str, list[dict]] | None:
    """Reuse a report only together with the evidence and audits it was built from."""
    try:
        report = path.read_text(encoding="utf-8")
        data = json.loads(evidence_path.read_text(encoding="utf-8").partition("\n\n")[2])
        if not isinstance(data, dict) or data.get("signature") != signature:
            return None
        if not isinstance(data["papers"], list) or not all(isinstance(r, dict) for r in data["papers"]):
            return None
        if len(data["reviews"]) != len(data["subqueries"]) or (data["papers"] and not data["scopes"]):
            return None
        if not report.strip() or data.get("report_sha256") != hashlib.sha256(report.encode()).hexdigest():
            return None
        for scope in data["scopes"]:
            if Path(scope).name != scope:
                return None
            citation = json.loads((audit_dir / f"{scope}.json").read_text(encoding="utf-8"))
            if citation.get("scope") != scope or not citation.get("citations"):
                return None
        for review in data["reviews"]:
            if Path(review).name != review or not (evidence_path.parent / review).stat().st_size:
                return None
        return report, data["papers"]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def _write_deep_reports(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir: Path,
    items: list[dict[str, str]],
    *,
    kind: str,
    output_dir_name: str,
    literature_dir_name: str,
    checkpoint: Any,
    checkpoint_prefix: str,
) -> list[dict]:
    if config.falcon_subqueries == 0:
        return []
    candidate = kind == "candidate"
    if candidate:
        top_n = config.falcon_top_candidates or config.detailed_candidate_count
        name_key, prefix = "candidate", "therapeutic_candidate"
        prompt_fn, sections = falcon_detailed_report_prompt, CANDIDATE_REPORT_SECTIONS
    else:
        top_n = config.falcon_top_assays or config.detailed_assay_count
        name_key, prefix = "strategy_name", "assay_hypothesis"
        prompt_fn, sections = falcon_assay_detailed_prompt, ASSAY_REPORT_SECTIONS

    # Do not inject earlier query-local [Pn] labels or reviews into a new paper set.
    config = replace(config, literature_source_context="", literature_review_context="")
    detailed_dir = run_dir / output_dir_name
    literature_dir = run_dir / literature_dir_name
    audit_dir = run_dir / "literature_strategy" / "citation_audit"
    detailed_dir.mkdir(exist_ok=True)
    literature_dir.mkdir(exist_ok=True)
    audit_all = []
    failures = []
    for index, item in enumerate(items[:top_n], 1):
        name = item.get(name_key, f"{kind}_{index}")
        short = _first_meaningful_word(name)
        key = f"{kind}_{index:02d}"
        ckpt_key = f"{checkpoint_prefix}.{key}" if checkpoint_prefix else ""
        stem = f"{key}_{slugify(name)}"
        path = detailed_dir / f"{stem}.md"
        copy_path = detailed_dir / f"{prefix}_{index}_{short}.txt"
        evidence_path = literature_dir / f"{stem}_evidence.md"
        failure_path = detailed_dir / f"{stem}_FAILED.md"
        item.pop("falcon_report", None)
        signature = hashlib.sha256(json.dumps([
            item, settings.model, settings.dry_run, config.validate_dois, config.falcon_subqueries,
            config.falcon_per_subquery_top_k, config.falcon_sectioned_report,
            config.literature_context_chars, config.use_fulltext_round2,
            config.falcon_per_query_review_words, config.fulltext_max_chars,
            config.literature_use_pubmed, config.literature_use_crossref,
            config.literature_use_semantic_scholar, config.question_goal,
        ], sort_keys=True).encode()).hexdigest()
        if (
            config.resume_existing and ckpt_key and checkpoint is not None
            and checkpoint.is_done(ckpt_key) and not failure_path.exists()
        ):
            cached = _resume_item(path, evidence_path, audit_dir, signature)
            if cached is not None:
                report, rows = cached
                item["falcon_report"] = report
                audit_all.extend(rows)
                write_text(copy_path, report)
                continue

        try:
            queries = _propose_subqueries(client, settings, config, item, config.falcon_subqueries)
            if settings.dry_run:
                audit, included, blocks = [], [], {}
            else:
                audit, included, blocks = _retrieve_evidence(config, queries, audit_dir=audit_dir)
            for row in audit:
                row.update({f"{kind}_index": index, kind: name, f"{kind}_short": short})
            audit_all.extend(audit)
            data = {"subqueries": queries, "papers": audit}
            header = f"# Evidence retrieved for {' '.join(name.split())}\n\n"
            write_text(evidence_path, header + json.dumps(data, indent=2, sort_keys=True))
            complete = _review_queries(
                config, settings, client, item, index, queries, included, blocks, literature_dir, audit_dir,
            )
            scope_prefix = f"{literature_dir.name}_{index:02d}"
            scopes = []
            if settings.dry_run:
                report = f"# Dry-run Falcon report for {name}\n\nRetrieval and synthesis skipped.\n"
            elif not included:
                report = f"# Falcon report for {name}\n\n[No usable retrieved evidence. Synthesis skipped.]\n"
                complete = False
            else:
                scopes = [
                    f"{scope_prefix}_query_{q:02d}"
                    for q in sorted({q for r in included for q in r["query_indices"]})
                ]
                block = "\n\n".join(blocks.values())
                if config.falcon_sectioned_report:
                    body, drafts = _generate_sectioned_report(
                        client, settings, config, item, block, sections=sections,
                        opener=f"Proposal for {name}" if candidate else f"Hypothesis: {name}",
                    )
                else:
                    prompt = prompt_fn(config, item, block)
                    write_text(run_dir / "prompts" / f"falcon_{scope_prefix}.md", prompt)
                    body = call_deepseek(client, settings, prompt, long_response=True)
                    drafts = [(prompt, body)]
                scopes.append(f"{scope_prefix}_report")
                report, cited = _audit_report(body, included, scopes[-1], audit_dir, config, settings, drafts)
                complete &= cited

            write_text(path, report)
            write_text(copy_path, report)
            item["falcon_report"] = report
            failure_path.unlink(missing_ok=True)
            if complete and ckpt_key and checkpoint is not None:
                data.update(
                    signature=signature, report_sha256=hashlib.sha256(report.encode()).hexdigest(),
                    scopes=scopes, reviews=[
                        f"query_{index}_{i}_{_first_meaningful_word(q['query'])}.txt"
                        for i, q in enumerate(queries, 1)
                    ],
                )
                write_text(evidence_path, header + json.dumps(data, indent=2, sort_keys=True))
                checkpoint.mark(ckpt_key)
            elif not complete:
                log_warning(f"Falcon {key}: insufficient evidence or citations; checkpoint skipped")
        except Exception as exc:
            failures.append(key)
            note = f"Falcon {key} failed: {type(exc).__name__}. Resume this cycle to retry."
            log_warning(note)
            write_text(failure_path, note + "\n")

    write_text(literature_dir / "audit.json", json.dumps(audit_all, indent=2, sort_keys=True))
    if failures:
        raise RuntimeError(f"Incomplete Falcon reports: {', '.join(failures)}")
    return audit_all


def write_candidate_deep_reports(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir: Path,
    candidates: list[dict[str, str]],
    *,
    output_dir_name: str = "therapeutic_candidate_detailed_hypotheses",
    literature_dir_name: str = "therapeutic_candidate_literature_reviews",
    checkpoint: Any = None,
    checkpoint_prefix: str = "",
) -> list[dict[str, Any]]:
    return _write_deep_reports(
        config, settings, client, run_dir, candidates, kind="candidate",
        output_dir_name=output_dir_name, literature_dir_name=literature_dir_name,
        checkpoint=checkpoint, checkpoint_prefix=checkpoint_prefix,
    )


def write_assay_deep_reports(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir: Path,
    assays: list[dict[str, str]],
    *,
    output_dir_name: str = "experimental_assay_detailed_hypotheses",
    literature_dir_name: str = "experimental_assay_literature_reviews",
    checkpoint: Any = None,
    checkpoint_prefix: str = "",
) -> list[dict[str, Any]]:
    return _write_deep_reports(
        config, settings, client, run_dir, assays, kind="assay",
        output_dir_name=output_dir_name, literature_dir_name=literature_dir_name,
        checkpoint=checkpoint, checkpoint_prefix=checkpoint_prefix,
    )
