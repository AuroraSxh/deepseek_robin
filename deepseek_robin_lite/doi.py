"""DOI extraction and Crossref validation for DeepSeek Robin-lite."""

from __future__ import annotations

import html
import json
import re
import time
import unicodedata
from dataclasses import asdict, dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from deepseek_robin_lite.rate_limit import rate_limited


CROSSREF_API_BASE = "https://api.crossref.org"
_PREFIX = r"(?:doi:\s*|https?://(?:dx\.)?doi\.org/)?"
_REGISTRANT = r"10\.[0-9]{4,9}/"
# A semicolon may be part of the suffix or separate adjacent DOI citations.
DOI_PATTERN = re.compile(
    rf"(?<![0-9]){_PREFIX}({_REGISTRANT}(?:(?![,;]{_PREFIX}{_REGISTRANT})"
    r"""[^\s\\"'<>*\x60|\[\]{}，。、：；！？（）【】“”‘’])+)""",
    re.IGNORECASE,
)
TRAILING_PUNCTUATION = ".,;:!?]}>'\"，。、：；！？）】”’"
USER_AGENT = "deepseek-robin-lite"
_CACHE_SCHEMA = 2
_CACHE_TTL = 24 * 60 * 60


def _plain_title(text: str) -> str:
    return html.unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", text or "")).strip()


def titles_match(a: str, b: str) -> bool:
    """Compare complete titles after typography normalization, not fuzzy similarity."""

    def normalize(text: str) -> list[str]:
        text = unicodedata.normalize("NFKC", _plain_title(text)).casefold()
        return re.findall(r"\w+|[+<>=]", text)

    left = normalize(a)
    return bool(left) and left == normalize(b)


def crossref_integrity_flags(message: dict[str, Any]) -> list[str]:
    """Flag both the affected article and the notice; corrections are not retractions."""
    flags = set()
    for key in ("updated-by", "update-to"):
        updates = message.get(key)
        if not isinstance(updates, list):
            continue
        for update in updates:
            if not isinstance(update, dict):
                continue
            kind = re.sub(r"[\s_]+", "-", str(update.get("type", "")).strip().lower())
            if kind in {"retraction", "withdrawal", "expression-of-concern"}:
                flags.add(kind)
    title = _plain_title(_first(message.get("title")))
    if re.match(r"^(retracted|retraction(?: notice)?)\s*[:\uFF1A]", title, re.I):
        flags.add("retraction")
    if re.match(r"^(withdrawn|withdrawal(?: notice)?)\s*[:\uFF1A]", title, re.I):
        flags.add("withdrawal")
    if re.match(r"^(?:editorial )?expression of concern\s*[:\uFF1A]", title, re.I):
        flags.add("expression-of-concern")
    return sorted(flags)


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


def _crossref_record(message: dict[str, Any], expected_doi: str) -> DOIRecord:
    returned_doi = message.get("DOI")
    if not isinstance(returned_doi, str) or returned_doi.strip().lower() != expected_doi:
        return DOIRecord(doi=expected_doi, valid=False, error="Crossref DOI mismatch")
    title = _plain_title(_first(message.get("title")))
    flags = crossref_integrity_flags(message)
    error = ""
    if flags:
        error = "Crossref integrity: " + ", ".join(flags)
    elif not title:
        error = "Crossref missing title"
    return DOIRecord(
        doi=expected_doi,
        valid=not error,
        title=title,
        journal=_first(message.get("container-title")),
        year=_extract_year(message),
        authors=_format_authors(message.get("author", [])),
        url=f"https://doi.org/{expected_doi}",
        error=error,
    )


def _crossref_message(request: Request, timeout: float) -> dict[str, Any]:
    with rate_limited(request.full_url), urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if isinstance(payload, dict) and payload.get("status") == "ok":
        message = payload.get("message")
        if isinstance(message, dict):
            return message
    return {}


class DOIValidator:
    """Validate DOIs against Crossref with a small on-disk cache."""

    def __init__(self, cache_path: str | Path | None = None, timeout: float = 10.0):
        self.cache_path = Path(cache_path) if cache_path else None
        self.timeout = timeout
        self.cache: dict[str, dict[str, Any]] = {}
        if self.cache_path and self.cache_path.exists():
            try:
                data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            if isinstance(data, dict) and data.get("schema") == _CACHE_SCHEMA:
                if isinstance(data.get("records"), dict):
                    self.cache = data["records"]

    def _cached(self, doi: str) -> DOIRecord | None:
        entry = self.cache.get(doi)
        if not isinstance(entry, dict):
            return None
        checked = entry.get("checked_at")
        if not isinstance(checked, (float, int)) or not 0 <= time.time() - checked < _CACHE_TTL:
            return None
        try:
            record = DOIRecord(**entry["record"])
        except (KeyError, TypeError):
            return None
        if (
            record.valid is True and record.doi == doi and record.source == "Crossref"
            and not record.error and record.url == f"https://doi.org/{doi}"
            and all(isinstance(value, str) for key, value in vars(record).items() if key != "valid")
            and _plain_title(record.title) and not crossref_integrity_flags({"title": record.title})
        ):
            return record
        return None

    def validate_many(self, dois: list[str]) -> list[DOIRecord]:
        records = [self.validate(doi) for doi in sorted(set(map(clean_doi, dois)) - {""})]
        self.save_cache()
        return records

    def validate(self, doi: str) -> DOIRecord:
        clean = clean_doi(doi)
        if not clean:
            return DOIRecord(doi=doi, valid=False, error="Invalid DOI format")
        cached = self._cached(clean)
        if cached:
            return cached
        self.cache.pop(clean, None)

        request = Request(
            f"{CROSSREF_API_BASE}/works/{quote(clean, safe='/')}",
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            message = _crossref_message(request, self.timeout)
            if not message:
                return DOIRecord(doi=clean, valid=False, error="Crossref invalid response")
            record = _crossref_record(message, clean)
        except HTTPError as exc:
            error = "DOI not found in Crossref" if exc.code == 404 else f"Crossref HTTP {exc.code}"
            record = DOIRecord(doi=clean, valid=False, error=error)
        except (OSError, HTTPException, ValueError) as exc:
            record = DOIRecord(doi=clean, valid=False, error=f"Crossref request failed: {type(exc).__name__}")

        if record.valid:
            self.cache[clean] = {"checked_at": time.time(), "record": asdict(record)}
        return record

    def search_works(self, query: str, rows: int = 5) -> list[DOIRecord]:
        """Search Crossref works and return DOI-backed metadata records."""

        if rows <= 0 or not query.strip():
            return []
        params = urlencode({"query.bibliographic": query, "rows": rows})
        request = Request(
            f"{CROSSREF_API_BASE}/works?{params}",
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            items = _crossref_message(request, self.timeout).get("items")
        except (OSError, HTTPException, ValueError):
            return []
        if not isinstance(items, list):
            return []
        records = []
        for item in items:
            if not isinstance(item, dict):
                continue
            doi = clean_doi(item.get("DOI", ""))
            if not doi:
                continue
            record = _crossref_record(item, doi)
            # A search hit cannot replace a dedicated DOI lookup in the cache.
            if record.valid and _record_matches_query(record, query):
                records.append(record)
        return records

    def save_cache(self) -> None:
        if not self.cache_path:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        data = {"schema": _CACHE_SCHEMA, "records": self.cache}
        self.cache_path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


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

    if not isinstance(doi, str):
        return ""
    value = doi.strip()
    link = re.fullmatch(r"\[[^\]]*\]\(([^ \n]+)\)", value)
    if link:
        value = link.group(1)
    value = re.sub(r"^doi[:\uFF1A]\s*", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value, flags=re.IGNORECASE)
    value = value.rstrip(TRAILING_PUNCTUATION)
    # A DOI can end in a balanced parenthesis; only remove excess delimiters.
    extra = value.count(")") - value.count("(")
    while extra > 0 and value.endswith(")"):
        value = value[:-1].rstrip(TRAILING_PUNCTUATION)
        extra -= 1
    match = DOI_PATTERN.fullmatch(value)
    return match.group(1).lower() if match else ""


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
        value = value[0]
    return value.strip() if isinstance(value, str) else ""


def _extract_year(metadata: dict[str, Any]) -> str:
    for key in ("published-print", "published-online", "published", "issued"):
        field = metadata.get(key)
        date_parts = field.get("date-parts") if isinstance(field, dict) else None
        if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list) and date_parts[0]:
            year = date_parts[0][0]
            if isinstance(year, (int, str)):
                return str(year)
    return ""


def _format_authors(authors: list[dict[str, Any]]) -> str:
    if not isinstance(authors, list):
        return ""
    names = []
    for author in authors[:6]:
        if not isinstance(author, dict):
            continue
        family = _first(author.get("family")) or _first(author.get("name"))
        given = _first(author.get("given"))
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
