"""DOI extraction and Crossref validation for DeepSeek Robin-lite."""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


CROSSREF_API_BASE = "https://api.crossref.org"
DOI_PATTERN = re.compile(r"(?:doi:\s*|https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/[^\s\"'<>]+)", re.IGNORECASE)
TRAILING_PUNCTUATION = ".,;:)]}>'\""
USER_AGENT = "deepseek-robin-lite/1.0 (mailto:unknown@example.com)"


@dataclass
class DOIRecord:
    """Normalized DOI validation result."""

    doi: str
    valid: bool
    title: str = ""
    journal: str = ""
    year: str = ""
    authors: str = ""
    url: str = ""
    source: str = "Crossref"
    error: str = ""


class DOIValidator:
    """Validate DOIs against Crossref with a small on-disk cache."""

    def __init__(self, cache_path: str | Path | None = None, timeout: float = 10.0):
        self.cache_path = Path(cache_path) if cache_path else None
        self.timeout = timeout
        self.cache: dict[str, dict[str, Any]] = {}
        self.last_request_time = 0.0
        if self.cache_path and self.cache_path.exists():
            try:
                self.cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self.cache = {}

    def validate_many(self, dois: list[str]) -> list[DOIRecord]:
        records = [self.validate(doi) for doi in sorted(set(clean_doi(doi) for doi in dois if clean_doi(doi)))]
        self.save_cache()
        return records

    def validate(self, doi: str) -> DOIRecord:
        clean = clean_doi(doi)
        if not clean:
            return DOIRecord(doi=doi, valid=False, error="Invalid DOI format")
        if clean in self.cache:
            return DOIRecord(**self.cache[clean])

        self._rate_limit()
        request = Request(
            f"{CROSSREF_API_BASE}/works/{quote(clean, safe='')}",
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            message = payload.get("message", {})
            record = DOIRecord(
                doi=message.get("DOI", clean),
                valid=payload.get("status") == "ok",
                title=_first(message.get("title")),
                journal=_first(message.get("container-title")),
                year=_extract_year(message),
                authors=_format_authors(message.get("author", [])),
                url=message.get("URL") or f"https://doi.org/{clean}",
            )
        except HTTPError as exc:
            error = "DOI not found in Crossref" if exc.code == 404 else f"Crossref HTTP {exc.code}"
            record = DOIRecord(doi=clean, valid=False, error=error)
        except (TimeoutError, URLError, json.JSONDecodeError) as exc:
            record = DOIRecord(doi=clean, valid=False, error=f"Crossref request failed: {exc}")

        if not record.error.startswith("Crossref request failed"):
            self.cache[clean] = asdict(record)
        return record

    def search_works(self, query: str, rows: int = 5) -> list[DOIRecord]:
        """Search Crossref works and return DOI-backed metadata records."""

        if rows <= 0 or not query.strip():
            return []
        self._rate_limit()
        params = urlencode({"query.bibliographic": query, "rows": rows, "select": "DOI,title,container-title,published-print,published-online,published,issued,author,URL"})
        request = Request(
            f"{CROSSREF_API_BASE}/works?{params}",
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (HTTPError, TimeoutError, URLError, json.JSONDecodeError):
            return []
        items = payload.get("message", {}).get("items", [])
        records = []
        for item in items:
            doi = clean_doi(str(item.get("DOI", "")))
            if not doi:
                continue
            record = DOIRecord(
                doi=doi,
                valid=True,
                title=_first(item.get("title")),
                journal=_first(item.get("container-title")),
                year=_extract_year(item),
                authors=_format_authors(item.get("author", [])),
                url=item.get("URL") or f"https://doi.org/{doi}",
            )
            if not _record_matches_query(record, query):
                continue
            self.cache.setdefault(doi, asdict(record))
            records.append(record)
        self.save_cache()
        return records

    def save_cache(self) -> None:
        if not self.cache_path:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(self.cache, indent=2, sort_keys=True), encoding="utf-8")

    def _rate_limit(self) -> None:
        elapsed = time.time() - self.last_request_time
        if elapsed < 0.1:
            time.sleep(0.1 - elapsed)
        self.last_request_time = time.time()


def extract_dois(text: str) -> list[str]:
    """Extract normalized DOI strings from free text."""

    dois: list[str] = []
    seen: set[str] = set()
    for match in DOI_PATTERN.finditer(text):
        doi = clean_doi(match.group(1))
        if doi and doi not in seen:
            seen.add(doi)
            dois.append(doi)
    return dois


def clean_doi(doi: str) -> str:
    """Normalize DOI strings from raw DOI, doi: prefix, or doi.org URL."""

    value = doi.strip()
    value = re.sub(r"^doi:\s*", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value, flags=re.IGNORECASE)
    value = value.rstrip(TRAILING_PUNCTUATION)
    while value.endswith(".") and value.count(".") > 1:
        value = value[:-1]
    if re.match(r"^10\.\d{4,9}/\S+$", value):
        return value
    return ""


def format_doi_markdown(records: list[DOIRecord]) -> str:
    """Render DOI validation records as a compact markdown audit section."""

    if not records:
        return "## DOI Validation\n\nNo DOI candidates were found in this review.\n"

    lines = ["## DOI Validation", ""]
    valid = [record for record in records if record.valid]
    invalid = [record for record in records if not record.valid]
    if valid:
        lines.extend(["### Verified references", ""])
        for record in valid:
            citation = format_reference(record)
            lines.append(f"- {citation}")
        lines.append("")
    if invalid:
        lines.extend(["### Rejected or unverified DOI candidates", ""])
        for record in invalid:
            lines.append(f"- {record.doi}: {record.error or 'not verified'}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def format_reference(record: DOIRecord) -> str:
    parts = []
    if record.authors:
        parts.append(record.authors)
    if record.year:
        parts.append(f"({record.year})")
    if record.title:
        parts.append(record.title)
    if record.journal:
        parts.append(record.journal)
    parts.append(f"DOI: {record.doi}")
    if record.url:
        parts.append(record.url)
    return ". ".join(parts)


def write_aggregate_reports(base_dir: str | Path, records: list[DOIRecord]) -> None:
    output_dir = Path(base_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    valid = [record for record in records if record.valid]
    output_dir.joinpath("doi_validation_report.json").write_text(
        json.dumps([asdict(record) for record in records], indent=2, sort_keys=True),
        encoding="utf-8",
    )
    lines = ["# Verified DOI References", ""]
    if valid:
        lines.extend(f"- {format_reference(record)}" for record in valid)
    else:
        lines.append("No verified DOI references were found.")
    output_dir.joinpath("verified_references.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def format_source_table(records: list[DOIRecord]) -> str:
    """Render verified literature records as source IDs for prompts."""

    if not records:
        return "[No Crossref-verified literature records retrieved for this query.]"
    lines = [
        "| source_id | title | year | journal | DOI |",
        "|---|---|---|---|---|",
    ]
    for index, record in enumerate(records, start=1):
        lines.append(
            "| CR-{index:03d} | {title} | {year} | {journal} | {doi} |".format(
                index=index,
                title=_escape_table(record.title),
                year=_escape_table(record.year),
                journal=_escape_table(record.journal),
                doi=_escape_table(record.doi),
            )
        )
    return "\n".join(lines)


def _first(value: Any) -> str:
    if isinstance(value, list) and value:
        return str(value[0])
    if value:
        return str(value)
    return ""


def _extract_year(metadata: dict[str, Any]) -> str:
    for key in ("published-print", "published-online", "published", "issued"):
        date_parts = metadata.get(key, {}).get("date-parts", [[]])
        if date_parts and date_parts[0]:
            year = date_parts[0][0]
            return "" if year is None else str(year)
    return ""


def _format_authors(authors: list[dict[str, Any]]) -> str:
    names = []
    for author in authors[:6]:
        family = author.get("family", "")
        given = author.get("given", "")
        names.append(" ".join(part for part in [given, family] if part))
    if len(authors) > 6:
        names.append("et al")
    return ", ".join(name for name in names if name)


def _escape_table(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _record_matches_query(record: DOIRecord, query: str) -> bool:
    stopwords = {
        "with",
        "from",
        "that",
        "this",
        "effect",
        "effects",
        "mechanism",
        "candidate",
        "hypothesis",
        "validation",
        "assay",
        "cell",
        "cells",
        "model",
        "models",
        "pathway",
        "pathways",
        "direct",
        "indirect",
    }
    query_tokens = {
        token.lower()
        for token in re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}", query)
        if token.lower() not in stopwords
    }
    if not query_tokens:
        return True
    haystack = f"{record.title} {record.journal}".lower()
    return any(token in haystack for token in query_tokens)
