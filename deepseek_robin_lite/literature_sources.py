"""Real literature retrieval pipeline (P0-2).

Round 1: harvest abstracts (cheap, used by DeepSeek for grounded review).
Round 2: fetch full text for top-K shortlisted papers using a tiered fallback
chain (PMC OA -> EuropePMC fullTextXML -> Unpaywall -> bioRxiv/medRxiv ->
abstract_only / metadata_only).

Copyright stance: full text is only injected into the LLM prompt and into the
on-disk Round 2 cache. It must NOT be embedded into final user-facing reports.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Iterable
from urllib.parse import quote, urlsplit

import httpx

try:
    from defusedxml import ElementTree as DET  # type: ignore[import-not-found]

    _parse_xml = DET.fromstring
except ImportError:  # pragma: no cover
    from xml.etree import ElementTree as ET

    _parse_xml = ET.fromstring

from deepseek_robin_lite.debug_log import log_info, log_warning
from deepseek_robin_lite.doi import clean_doi, crossref_integrity_flags
from deepseek_robin_lite.rate_limit import rate_limited


NCBI_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
CROSSREF_BASE = "https://api.crossref.org/works"
SEMANTIC_SCHOLAR_BASE = "https://api.semanticscholar.org/graph/v1"
UNPAYWALL_BASE = "https://api.unpaywall.org/v2"
EUROPEPMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
BIORXIV_DETAIL = "https://api.biorxiv.org/details/{server}/{doi}"

DEFAULT_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
USER_AGENT_BASE = "deepseek-robin-lite/2.0"
ABSTRACT_TTL_SECONDS = 24 * 60 * 60
EXCLUDED_FLAGS = {"retraction", "withdrawal"}
CROSSREF_WORK_TYPES = ("journal-article", "posted-content", "proceedings-article", "book-chapter", "report")


@dataclass
class Paper:
    """Normalized literature record used across Round 1 and Round 2."""

    pmid: str = ""
    pmcid: str = ""
    doi: str = ""
    title: str = ""
    abstract: str = ""
    journal: str = ""
    year: str = ""
    authors: list[str] = field(default_factory=list)
    mesh_terms: list[str] = field(default_factory=list)
    pub_types: list[str] = field(default_factory=list)
    source_tier: str = ""  # which source produced the record
    raw_score: float = 0.0
    sources: list[str] = field(default_factory=list)
    integrity_flags: list[str] = field(default_factory=list)
    notice_targets: list[str] = field(default_factory=list)

    @property
    def primary_id(self) -> str:
        return self.pmid or self.pmcid or self.doi or self.title[:80]

    @property
    def pubmed_url(self) -> str:
        if self.pmid:
            return f"https://pubmed.ncbi.nlm.nih.gov/{self.pmid}/"
        if self.doi:
            return f"https://doi.org/{self.doi}"
        if self.pmcid:
            return f"https://pmc.ncbi.nlm.nih.gov/articles/{self.pmcid}/"
        return ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _user_agent(email: str) -> str:
    if email:
        return f"{USER_AGENT_BASE} (mailto:{email})"
    return USER_AGENT_BASE


def _politeness_params(email: str) -> dict[str, str]:
    params = {"tool": "deepseek_robin_lite"}
    if email:
        params["email"] = email
    return params


def _safe_get(url: str, *, params: dict[str, str] | None = None, headers: dict[str, str] | None = None) -> httpx.Response | None:
    # Query strings and exception messages can include research questions or emails.
    host = urlsplit(url).hostname
    with rate_limited(url):
        try:
            with httpx.Client(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
                response = client.get(url, params=params, headers=headers or {})
                if response.status_code >= 400:
                    log_warning(f"Literature: {host} HTTP {response.status_code}", echo=response.status_code != 404)
                    return None
                return response
        except httpx.HTTPError as exc:
            log_warning(f"Literature: {host} {type(exc).__name__}")
            return None


def _query_digest(query: str, source: str, limit: int) -> str:
    key = f"abstract-v2|{source}|{limit}|{query.strip()}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _id_digest(paper: Paper) -> str:
    seed = "fulltext-v2|" + "|".join(sorted(paper_keys(paper)))
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]


def _cache_round1(cache_dir: Path, source: str, query: str, limit: int) -> Path:
    sub = cache_dir / "round1_abstracts"
    sub.mkdir(parents=True, exist_ok=True)
    return sub / f"{source}_{_query_digest(query, source, limit)}.json"


def _cache_round2(cache_dir: Path, paper: Paper) -> Path:
    sub = cache_dir / "round2_fulltext"
    sub.mkdir(parents=True, exist_ok=True)
    return sub / f"{_id_digest(paper)}.json"


def _load_json_cache(path: Path, *, ttl: int | None = None) -> Any:
    try:
        if ttl is not None and time.time() - path.stat().st_mtime >= ttl:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        log_warning(f"Literature: unreadable cache {path.name}; refetching")
        return None


def _save_json_cache(path: Path, payload: Any) -> None:
    # Never persist transient source errors as a durable "zero results" verdict.
    if not payload:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            json.dump(payload, handle, sort_keys=True)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _cached_papers(path: Path) -> list[Paper] | None:
    cached = _load_json_cache(path, ttl=ABSTRACT_TTL_SECONDS)
    if not cached or not isinstance(cached, list):
        return None
    try:
        return [Paper(**item) for item in cached]
    except TypeError:
        log_warning(f"Literature: invalid record in {path.name}; refetching")
        return None


# ---------------------------------------------------------------------------
# Round 1: abstract harvest
# ---------------------------------------------------------------------------


def search_abstracts(
    query: str,
    *,
    limit: int = 50,
    cache_dir: str | Path = ".deepseek_robin_lite_cache/literature",
    email: str = "",
    use_pubmed: bool = True,
    use_crossref: bool = True,
    use_semantic_scholar: bool = True,
) -> list[Paper]:
    """Return deduplicated papers, excluding explicit retractions and withdrawals."""

    if not query.strip() or limit <= 0:
        return []
    results: list[Paper] = []
    for enabled, source, search in [
        (use_pubmed, "pubmed", _pubmed_search),
        (use_crossref, "crossref", _crossref_search),
        (use_semantic_scholar, "semantic_scholar", _semantic_scholar_search),
    ]:
        if not enabled:
            continue
        digest = _query_digest(query, source, limit)
        try:
            records = search(query, limit, Path(cache_dir), email)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            log_warning(f"Literature: {source} {digest} invalid response ({type(exc).__name__})")
            continue
        log_info(f"Literature: {source} {digest} returned {len(records)} records")
        results.extend(records)
    return merge_papers(results)


def _normalized_pmcid(value: str) -> str:
    number = value.strip().upper().removeprefix("PMC")
    return f"PMC{number}" if re.fullmatch(r"[1-9][0-9]*", number) else ""


def paper_keys(paper: Paper) -> set[str]:
    """Keep identifier namespaces separate; title only identifies records without IDs."""
    keys = set()
    if re.fullmatch(r"[1-9][0-9]*", paper.pmid.strip()):
        keys.add("pmid:" + paper.pmid.strip())
    if pmcid := _normalized_pmcid(paper.pmcid):
        keys.add("pmcid:" + pmcid)
    if doi := clean_doi(paper.doi):
        keys.add("doi:" + doi.lower())
    if not keys and paper.title.strip():
        keys.add("title:" + " ".join(paper.title.casefold().split()))
    return keys


def merge_papers(papers: Iterable[Paper]) -> list[Paper]:
    """Merge shared IDs transitively without borrowing metadata across conflicting IDs."""
    records: dict[int, Paper] = {}
    by_key: dict[str, int] = {}
    excluded: dict[str, set[str]] = {}
    for index, original in enumerate(papers):
        keys = paper_keys(original)
        if not keys:
            continue
        paper = replace(
            original,
            pmid=original.pmid.strip() if any(k.startswith("pmid:") for k in keys) else "",
            pmcid=_normalized_pmcid(original.pmcid),
            doi=clean_doi(original.doi),
            sources=list(dict.fromkeys(filter(None, [original.source_tier, *original.sources]))),
        )
        reasons = EXCLUDED_FLAGS.intersection(paper.integrity_flags)
        if reasons:
            for key in keys.union(paper.notice_targets):
                excluded.setdefault(key, set()).update(reasons)
        matches = sorted({by_key[key] for key in keys if key in by_key})
        if matches:
            group = [records[i] for i in matches] + [paper]
            if any(
                len({v.lower() for p in group if (v := getattr(p, field_name))}) > 1
                for field_name in ("doi", "pmid", "pmcid")
            ):
                log_warning(f"Literature: conflicting identifiers for {paper.primary_id!r}; ignoring later record")
                continue
            index = matches[0]
            for previous in matches[1:]:
                del records[previous]
            group.sort(key=lambda p: p.source_tier != "pubmed")
            paper = group[0]
            for other in group[1:]:
                for name in ("pmid", "pmcid", "doi", "abstract", "title", "journal", "year", "source_tier"):
                    if not getattr(paper, name):
                        setattr(paper, name, getattr(other, name))
                for name in ("authors", "mesh_terms", "pub_types", "sources", "integrity_flags", "notice_targets"):
                    setattr(paper, name, list(dict.fromkeys(getattr(paper, name) + getattr(other, name))))
        records[index] = paper
        by_key.update(dict.fromkeys(paper_keys(paper), index))

    accepted = []
    for paper in records.values():
        reasons = set().union(*(excluded.get(key, set()) for key in paper_keys(paper)))
        if reasons:
            log_warning(
                f"Literature: excluded {paper.primary_id!r} from {','.join(paper.sources)}: "
                + ", ".join(sorted(reasons))
            )
        else:
            accepted.append(paper)
    return accepted


_merge_papers = merge_papers


def _pubmed_search(query: str, limit: int, cache_dir: Path, email: str) -> list[Paper]:
    cache_path = _cache_round1(cache_dir, "pubmed", query, limit)
    cached = _cached_papers(cache_path)
    if cached is not None:
        return cached

    esearch_params = {
        "db": "pubmed",
        "term": query,
        "retmode": "json",
        "retmax": str(limit),
        "sort": "relevance",
        **_politeness_params(email),
    }
    response = _safe_get(
        f"{NCBI_BASE}/esearch.fcgi",
        params=esearch_params,
        headers={"User-Agent": _user_agent(email)},
    )
    if response is None:
        return []
    ids = response.json()["esearchresult"]["idlist"]
    if not ids:
        return []

    efetch_params = {
        "db": "pubmed",
        "id": ",".join(ids),
        "retmode": "xml",
        **_politeness_params(email),
    }
    fetch_response = _safe_get(
        f"{NCBI_BASE}/efetch.fcgi",
        params=efetch_params,
        headers={"User-Agent": _user_agent(email)},
    )
    papers: list[Paper] = []
    if fetch_response is not None:
        papers = _parse_pubmed_xml(fetch_response.text)
        if not papers:
            log_warning("Literature: PubMed returned no parseable records for matched IDs")
    _save_json_cache(cache_path, [paper.to_dict() for paper in papers])
    return papers


def _parse_pubmed_xml(xml_text: str) -> list[Paper]:
    try:
        root = _parse_xml(xml_text.encode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    papers: list[Paper] = []
    for article in root.findall(".//PubmedArticle"):
        pmid = (article.findtext("MedlineCitation/PMID") or "").strip()
        title_el = article.find(".//ArticleTitle")
        title = "".join(title_el.itertext()).strip() if title_el is not None else ""
        abstract_parts: list[str] = []
        for ab in article.findall(".//Abstract/AbstractText"):
            label = ab.attrib.get("Label")
            text = "".join(ab.itertext()).strip()
            if not text:
                continue
            abstract_parts.append(f"{label}: {text}" if label else text)
        abstract = " ".join(abstract_parts)
        journal_el = article.find(".//Journal/Title")
        journal = (journal_el.text or "").strip() if journal_el is not None else ""
        year = ""
        year_el = article.find(".//Article/Journal/JournalIssue/PubDate/Year")
        if year_el is None:
            year_el = article.find(".//Article/Journal/JournalIssue/PubDate/MedlineDate")
        if year_el is not None and year_el.text:
            match = re.search(r"\d{4}", year_el.text)
            year = match.group(0) if match else ""
        # ArticleIdList also occurs under ReferenceList; those IDs belong to cited work.
        ids = {
            aid.get("IdType"): aid.text.strip()
            for aid in article.findall("PubmedData/ArticleIdList/ArticleId") if aid.text
        }
        doi = ids.get("doi") or next(
            (
                node.text for node in article.findall("MedlineCitation/Article/ELocationID[@EIdType='doi']")
                if node.text and node.get("ValidYN") != "N"
            ),
            "",
        )
        pmcid = ids.get("pmc", "")
        authors: list[str] = []
        for author in article.findall(".//Author"):
            last = (author.findtext("LastName") or "").strip()
            initials = (author.findtext("Initials") or "").strip()
            if last:
                authors.append((last + " " + initials).strip())
        mesh_terms = [
            (mh.findtext("DescriptorName") or "").strip()
            for mh in article.findall(".//MeshHeading")
            if mh.findtext("DescriptorName")
        ]
        pub_types = [
            (pt.text or "").strip()
            for pt in article.findall(".//PublicationTypeList/PublicationType")
            if pt.text
        ]
        flags = set(crossref_integrity_flags({"title": [title]}))
        targets = []
        if {"Retracted Publication", "Retraction of Publication"}.intersection(pub_types):
            flags.add("retraction")
        if "Expression of Concern" in pub_types:
            flags.add("expression-of-concern")
        for correction in article.findall("MedlineCitation/CommentsCorrectionsList/CommentsCorrections"):
            kind = correction.get("RefType")
            if kind in {"RetractionIn", "RetractionOf", "RetractedandRepublishedIn"}:
                flags.add("retraction")
                if kind == "RetractionOf" and (target := correction.findtext("PMID")):
                    targets.append("pmid:" + target.strip())
            elif kind in {"ExpressionOfConcernIn", "ExpressionOfConcernFor"}:
                flags.add("expression-of-concern")
        if not pmid and not title:
            continue
        papers.append(
            Paper(
                pmid=pmid,
                pmcid=pmcid,
                doi=doi,
                title=title,
                abstract=abstract,
                journal=journal,
                year=year,
                authors=authors,
                mesh_terms=mesh_terms,
                pub_types=pub_types,
                source_tier="pubmed",
                integrity_flags=sorted(flags),
                notice_targets=targets,
            )
        )
    return papers


def _crossref_search(query: str, limit: int, cache_dir: Path, email: str) -> list[Paper]:
    cache_path = _cache_round1(cache_dir, "crossref", query, limit)
    cached = _cached_papers(cache_path)
    if cached is not None:
        return cached

    select = "DOI,title,container-title,abstract,published,author,type,update-to,updated-by"
    params = {
        "query.bibliographic": query,
        "rows": str(limit),
        "select": select,
        "filter": ",".join("type:" + kind for kind in CROSSREF_WORK_TYPES),
        **({"mailto": email} if email else {}),
    }
    response = _safe_get(
        CROSSREF_BASE,
        params=params,
        headers={"User-Agent": _user_agent(email)},
    )
    if response is None:
        return []
    items = response.json()["message"]["items"]
    papers: list[Paper] = []
    for item in items:
        doi = (item.get("DOI") or "").strip()
        title_value = item.get("title")
        title = title_value[0] if isinstance(title_value, list) and title_value else ""
        journal_value = item.get("container-title")
        journal = (
            journal_value[0] if isinstance(journal_value, list) and journal_value else ""
        )
        raw_abstract = item.get("abstract") or ""
        abstract = re.sub(r"<[^>]+>", " ", raw_abstract).strip()
        year = ""
        for key in ("published-print", "published-online", "published", "issued"):
            parts = item.get(key, {}).get("date-parts", [[]]) if isinstance(item.get(key), dict) else None
            if parts and parts[0]:
                year_value = parts[0][0]
                if year_value is not None:
                    year = str(year_value)
                    break
        authors: list[str] = []
        for author in item.get("author", []) or []:
            family = author.get("family", "") if isinstance(author, dict) else ""
            given = author.get("given", "") if isinstance(author, dict) else ""
            name = " ".join(part for part in [family, given] if part)
            if name:
                authors.append(name)
        pub_types = [str(item.get("type", ""))] if item.get("type") else []
        targets = [
            "doi:" + target.lower()
            for update in item.get("update-to") or []
            if isinstance(update, dict) and update.get("type") in EXCLUDED_FLAGS
            and (target := clean_doi(update.get("DOI") or ""))
        ]
        if not doi and not title:
            continue
        papers.append(
            Paper(
                doi=doi,
                title=title,
                abstract=abstract,
                journal=journal,
                year=year,
                authors=authors,
                pub_types=pub_types,
                source_tier="crossref",
                integrity_flags=crossref_integrity_flags(item),
                notice_targets=targets,
            )
        )
    _save_json_cache(cache_path, [paper.to_dict() for paper in papers])
    return papers


def _semantic_scholar_search(query: str, limit: int, cache_dir: Path, email: str) -> list[Paper]:
    cache_path = _cache_round1(cache_dir, "semantic_scholar", query, limit)
    cached = _cached_papers(cache_path)
    if cached is not None:
        return cached

    fields = "title,abstract,authors,year,venue,externalIds"
    params = {
        "query": query,
        "limit": str(min(limit, 100)),
        "fields": fields,
    }
    response = _safe_get(
        f"{SEMANTIC_SCHOLAR_BASE}/paper/search",
        params=params,
        headers={"User-Agent": _user_agent(email), "Accept": "application/json"},
    )
    if response is None:
        return []
    data = response.json()["data"]
    papers: list[Paper] = []
    for item in data:
        external = item.get("externalIds") or {}
        pmid = str(external.get("PubMed") or "").strip()
        doi = str(external.get("DOI") or "").strip()
        pmcid = str(external.get("PubMedCentral") or "").strip()
        title = str(item.get("title") or "").strip()
        abstract = str(item.get("abstract") or "").strip()
        venue = str(item.get("venue") or "").strip()
        year = str(item.get("year") or "").strip()
        authors = [str(a.get("name") or "") for a in (item.get("authors") or []) if a]
        if not (pmid or doi or title):
            continue
        papers.append(
            Paper(
                pmid=pmid,
                doi=doi,
                pmcid=pmcid,
                title=title,
                abstract=abstract,
                journal=venue,
                year=year,
                authors=[a for a in authors if a],
                source_tier="semantic_scholar",
                integrity_flags=crossref_integrity_flags({"title": [title]}),
            )
        )
    _save_json_cache(cache_path, [paper.to_dict() for paper in papers])
    return papers


# ---------------------------------------------------------------------------
# Round 2: tiered full-text fetch
# ---------------------------------------------------------------------------


@dataclass
class FullTextResult:
    text: str = ""
    tier: str = "abstract_only"

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "tier": self.tier}


def fetch_fulltext(
    paper: Paper,
    *,
    cache_dir: str | Path = ".deepseek_robin_lite_cache/literature",
    email: str = "",
    max_chars: int = 60000,
) -> FullTextResult:
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    cache_dir = Path(cache_dir)
    cache_path = _cache_round2(cache_dir, paper)
    cached = _load_json_cache(cache_path)
    cached_excerpt = None
    if isinstance(cached, dict) and isinstance(cached.get("text"), str) and cached.get("tier"):
        text = cached["text"]
        if text:
            truncated = bool(cached.get("truncated"))
            cached_excerpt = FullTextResult(
                text=_truncate(text, min(len(text), max_chars), truncated=truncated), tier=cached["tier"],
            )
            if not truncated or len(text) >= max_chars:
                return cached_excerpt

    sources = [
        ("pmc_oa", lambda: _try_pmc_oa(paper, email)),
        ("europepmc_fulltext", lambda: _try_europepmc(paper, email)),
        ("unpaywall_pdf", lambda: _try_unpaywall(paper, email)),
        ("biorxiv", lambda: _try_biorxiv(paper, email)),
    ]
    for tier, fn in sources:
        try:
            text = fn()
        except Exception as exc:  # Keep other providers available after a parser error.
            log_warning(f"Literature: {tier} failed ({type(exc).__name__})")
            continue
        text = text.strip()
        if text and text != paper.abstract.strip():
            _save_json_cache(cache_path, {
                "text": text[:max_chars], "tier": tier, "truncated": len(text) > max_chars,
            })
            return FullTextResult(text=_truncate(text, max_chars), tier=tier)

    # A network failure must not disable future full-text enrichment for this paper.
    if cached_excerpt:
        return cached_excerpt
    tier = "abstract_only" if paper.abstract.strip() else "metadata_only"
    return FullTextResult(text=_truncate(paper.abstract, max_chars), tier=tier)


def _truncate(text: str, max_chars: int, *, truncated: bool = False) -> str:
    text = text.strip()
    if len(text) <= max_chars and not truncated:
        return text
    marker = "\n\n[...truncated]"
    if max_chars <= len(marker):
        return text[:max_chars]
    return text[:max_chars - len(marker)].rstrip() + marker


def _try_pmc_oa(paper: Paper, email: str) -> str:
    if not paper.pmcid:
        return ""
    pmcid = _normalized_pmcid(paper.pmcid).removeprefix("PMC")
    if not pmcid:
        return ""
    params = {"db": "pmc", "id": pmcid, "retmode": "xml", **_politeness_params(email)}
    response = _safe_get(
        f"{NCBI_BASE}/efetch.fcgi",
        params=params,
        headers={"User-Agent": _user_agent(email)},
    )
    if response is None:
        return ""
    return _extract_nxml_text(response.text, paper)


def _extract_nxml_text(xml_text: str, paper: Paper | None = None) -> str:
    try:
        root = _parse_xml(xml_text.encode("utf-8"))
    except Exception:  # noqa: BLE001
        return ""
    article = next((el for el in root.iter() if el.tag.rsplit("}", 1)[-1] == "article"), None)
    if article is None:
        return ""
    if paper:
        # Refuse a mismatched article, without requiring a DOI on every OA paper.
        for aid in article.findall("./{*}front/{*}article-meta/{*}article-id"):
            value = (aid.text or "").strip()
            kind = aid.get("pub-id-type")
            if kind == "doi" and paper.doi and clean_doi(value).lower() != clean_doi(paper.doi).lower():
                return ""
            if kind in {"pmc", "pmcid"} and paper.pmcid and _normalized_pmcid(value) != _normalized_pmcid(paper.pmcid):
                return ""
            if kind == "pmid" and paper.pmid and value != paper.pmid:
                return ""
    body = article.find("./{*}body")
    nodes = body.iter() if body is not None else article.findall("./{*}p")
    parts: list[str] = []
    has_paragraph = False
    for sec in nodes:
        tag = sec.tag.rsplit("}", 1)[-1]
        if tag in {"title", "p"}:
            text = " ".join("".join(sec.itertext()).split())
            if text:
                parts.append(text)
                has_paragraph |= tag == "p"
    return "\n\n".join(parts) if has_paragraph else ""


def _try_europepmc(paper: Paper, email: str) -> str:
    paper_id = _normalized_pmcid(paper.pmcid)
    if not paper_id:
        return ""
    url = f"{EUROPEPMC_BASE}/{paper_id}/fullTextXML"
    response = _safe_get(url, headers={"User-Agent": _user_agent(email)})
    if response is None:
        return ""
    return _extract_nxml_text(response.text, paper)


def _try_unpaywall(paper: Paper, email: str) -> str:
    if not paper.doi or not email:
        return ""  # Unpaywall requires email and a DOI
    url = f"{UNPAYWALL_BASE}/{quote(paper.doi, safe='/')}"
    response = _safe_get(
        url,
        params={"email": email},
        headers={"User-Agent": _user_agent(email)},
    )
    if response is None:
        return ""
    try:
        payload = response.json()
    except json.JSONDecodeError:
        return ""
    if payload.get("doi") and clean_doi(payload["doi"]).lower() != clean_doi(paper.doi).lower():
        return ""
    locations = [payload.get("best_oa_location"), *(payload.get("oa_locations") or [])]
    url_for_pdf = next((loc["url_for_pdf"] for loc in locations if loc and loc.get("url_for_pdf")), "")
    if not url_for_pdf:
        return ""
    pdf_response = _safe_get(url_for_pdf, headers={"User-Agent": _user_agent(email)})
    if pdf_response is None:
        return ""
    if pdf_response.content.startswith(b"%PDF-"):
        return _extract_pdf_text(pdf_response.content)
    return ""


def _extract_pdf_text(content: bytes) -> str:
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ImportError:
        return ""
    import io

    try:
        reader = PdfReader(io.BytesIO(content))
    except Exception:  # noqa: BLE001
        return ""
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001
            continue
    return "\n\n".join(part.strip() for part in pages if part and part.strip())


def _try_biorxiv(paper: Paper, email: str) -> str:
    if not paper.doi.startswith(("10.1101/", "10.64898/")):
        return ""
    for server in ("biorxiv", "medrxiv"):
        url = BIORXIV_DETAIL.format(server=server, doi=quote(paper.doi, safe="/"))
        response = _safe_get(url, headers={"User-Agent": _user_agent(email)})
        if response is None:
            continue
        try:
            data = response.json()
        except json.JSONDecodeError:
            continue
        collection = data.get("collection") or []
        if not collection:
            continue
        record = collection[-1]
        if clean_doi(record.get("doi") or "").lower() != clean_doi(paper.doi).lower():
            continue
        jatsxml_url = record.get("jatsxml") or ""
        if jatsxml_url:
            jats = _safe_get(jatsxml_url, headers={"User-Agent": _user_agent(email)})
            if jats is not None and jats.text:
                text = _extract_nxml_text(jats.text, paper)
                if text:
                    return text
    return ""


# ---------------------------------------------------------------------------
# BM25 rerank helpers
# ---------------------------------------------------------------------------


def rerank_papers(query: str, papers: list[Paper], *, top_k: int) -> list[Paper]:
    """Rank all papers, including small batches where a BM25 IDF can be zero."""

    if not papers or top_k <= 0:
        return []
    corpus = [
        " ".join(filter(None, [paper.title, paper.abstract, " ".join(paper.mesh_terms)]))
        for paper in papers
    ]
    scores = _bag_of_words_scores(query, corpus)
    if len(papers) >= 3 and any(scores):
        try:
            from rank_bm25 import BM25Okapi  # type: ignore[import-not-found]
        except ImportError:
            pass
        else:
            bm25 = BM25Okapi([_tokenize(doc) for doc in corpus])
            bm25_scores = bm25.get_scores(_tokenize(query))
            if max(bm25_scores) > 0:
                scores = bm25_scores
    ranked = sorted(
        zip(papers, scores),
        key=lambda pair: (pair[1], bool(pair[0].abstract), bool(pair[0].pmid or pair[0].doi)),
        reverse=True,
    )
    selected = []
    for paper, score in ranked[:top_k]:
        paper.raw_score = float(score)
        selected.append(paper)
    return selected


def _tokenize(text: str) -> list[str]:
    return [token.lower() for token in re.findall(r"[A-Za-z0-9_]{2,}", text)]


def _bag_of_words_scores(query: str, corpus: list[str]) -> list[float]:
    query_tokens = set(_tokenize(query))
    if not query_tokens:
        return [0.0] * len(corpus)
    return [float(sum(1 for token in _tokenize(doc) if token in query_tokens)) for doc in corpus]
