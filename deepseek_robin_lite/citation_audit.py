"""Check source identity separately from the scientific interpretation of a claim."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, replace
from pathlib import Path

from deepseek_robin_lite.configuration import RobinLiteConfiguration
from deepseek_robin_lite.doi import DOI_PATTERN, DOIValidator, clean_doi, titles_match
from deepseek_robin_lite.utils import write_text


_LABEL = r"(?:(?:Q\d+:)?P\d+|CR-\d+)"
_TAG = re.compile(rf"\[\s*({_LABEL})\s*\]", re.I)
_GROUP = re.compile(rf"\[\s*({_LABEL}(?:\s*[,;，；]\s*{_LABEL})+)\s*\]", re.I)
_PMID = re.compile(r"(?:\bPMID\s*[:：#]?\s*|https?://pubmed\.ncbi\.nlm\.nih\.gov/)(\d+)(?!\d)", re.I)
_PMCID = re.compile(r"\bPMC\d+\b", re.I)
_WORDS = re.compile(r"[a-z0-9-]{4,}|[\u4e00-\u9fff]{2,}", re.I)


def _check_rows(rows: list[dict], audit_dir: Path, config: RobinLiteConfiguration):
    """A DOI must refer to this title, not just resolve to *a* work."""
    lookups = {}
    if config.validate_dois:
        dois = {clean_doi(row.get("doi") or "") for row in rows if row.get("title")
                and not row.get("integrity_flags") and row.get("tier") != "metadata_only"}
        dois.discard("")
        if dois:
            validator = DOIValidator(audit_dir.parent / "doi_validation" / "crossref_cache.json",
                                     timeout=config.doi_validation_timeout)
            lookups = {r.doi: r for r in validator.validate_many(sorted(dois))}
    checked, decisions = [], []
    for original in rows:
        row = dict(original)
        doi = clean_doi(row.get("doi") or "")
        pmid = str(row.get("pmid") or "")
        if not re.fullmatch(r"[1-9]\d{0,8}", pmid):
            pmid = ""
        decision = {"paper_index": row["paper_index"], "doi": doi, "pmid": pmid,
                    "title": row.get("title", ""), "status": "retrieved_only"}
        decisions.append(decision)
        if row.get("integrity_flags") or not row.get("title") or row.get("tier") == "metadata_only":
            decision.update(status="excluded", reason=row.get("integrity_flags") or "missing title or text")
            continue
        if doi and config.validate_dois:
            record = lookups.get(doi)
            if record is None:
                decision.update(status="excluded", reason="no matching Crossref result")
                continue
            if record.valid and not titles_match(row["title"], record.title):
                record = replace(record, valid=False, error="Retrieved title differs from Crossref")
            decision["crossref"] = asdict(record)
            if record.valid:
                decision["status"] = "doi_and_title_matched"
            else:
                sources = row.get("sources") or [row.get("source_tier")]
                if (pmid and "pubmed" in sources and record.error.startswith(
                        ("Crossref request failed:", "Crossref HTTP ", "DOI not found in Crossref"))):
                    decision["status"] = "pubmed_only"
                    doi = ""
                else:
                    decision.update(status="excluded", reason=record.error)
                    continue
        if not doi and not pmid:
            decision.update(status="excluded", reason="no usable identifier")
            continue
        checked.append({**row, "doi": doi, "pmid": pmid, "verification": decision["status"]})
    return checked, decisions


def verified_rows(rows: list[dict], audit_dir: Path, config: RobinLiteConfiguration) -> list[dict]:
    return _check_rows(rows, audit_dir, config)[0]


def _passage(line: str, text: str) -> str:
    """Locate a possible excerpt for human review. Overlap is not entailment."""
    terms = set(_WORDS.findall(line.casefold()))
    best, score = "", 0
    for passage in re.split(r"(?<=[.!?。！？])\s+|\n+", text):
        overlap = len(terms.intersection(_WORDS.findall(passage.casefold())))
        if overlap > score:
            best, score = passage, overlap
    return best.strip()[:600]


def _filter(text: str, rows: list[dict], scope: str, audit_dir: Path) -> str:
    by_id = {}
    for row in rows:
        label = row.get("label") or f"P{row['paper_index']}"
        by_id[label] = row
        for key in ("doi", "pmid", "pmcid"):
            if row.get(key):
                by_id[str(row[key])] = row
    removed, citations, output = [], [], []
    for number, line in enumerate(text.splitlines(), 1):
        found = {}

        def check(match, key, kind, tail=""):
            if key and key in by_id:
                row = by_id[key]
                label = row.get("label") or f"P{row['paper_index']}"
                found[label] = row
                return match.group(0)
            removed.append({"line": number, "id": match.group(0), "kind": kind})
            return f"[unverified {kind} removed]" + tail

        def doi_check(match):
            value = clean_doi(match.group(1))
            return check(match, value, "DOI", match.group(1)[len(value):] if value else "")

        line = DOI_PATTERN.sub(doi_check, line)
        line = _PMID.sub(lambda m: check(m, m[1], "PMID"), line)
        line = _PMCID.sub(lambda m: check(m, m[0].upper(), "PMCID"), line)
        line = _GROUP.sub(lambda m: "".join(f"[{tag}]" for tag in re.split(r"\s*[,;，；]\s*", m[1])), line)
        line = _TAG.sub(lambda m: check(m, m[1].upper(), "source"), line)
        for label, row in found.items():
            citations.append({"line": number, "text": line, "label": label,
                              "candidate_passage": _passage(line, row.get("evidence_text", ""))})
        output.append(line)
    metadata = [{k: v for k, v in r.items() if k != "evidence_text"} for r in rows]
    report = {"scope": scope, "claim_support": "not_assessed", "rows": metadata,
              "removed": removed, "citations": citations}
    write_text(audit_dir / f"{scope}.json", json.dumps(report, ensure_ascii=False, indent=2))
    return "\n".join(output) + ("\n" if text.endswith("\n") else "")


def audit_text(text: str, rows: list[dict], *, scope: str, audit_dir: Path,
               config: RobinLiteConfiguration) -> str:
    checked = verified_rows(rows, audit_dir, config)
    return _filter(text, checked, scope, audit_dir)


def audit_downstream(text: str, run_dir: Path, config: RobinLiteConfiguration, scope: str) -> str:
    """Use the cycle's scoped evidence labels, never a query-local [P1] from another search."""
    directory = run_dir / "literature_strategy"
    registry = directory / "source_registry.json"
    rows = json.loads(registry.read_text(encoding="utf-8")) if registry.exists() else []
    return _filter(text, rows, scope, directory / "citation_audit")
