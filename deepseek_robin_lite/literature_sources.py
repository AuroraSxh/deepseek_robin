"""Real literature retrieval pipeline (P0-2).

Round 1: harvest abstracts (cheap, used by DeepSeek for grounded review).
Round 2: fetch full text for top-K shortlisted papers using a tiered fallback
chain (PMC OA -> EuropePMC fullTextXML -> Unpaywall -> bioRxiv/medRxiv ->
abstract_only).

Copyright stance: full text is only injected into the LLM prompt and into the
on-disk Round 2 cache. It must NOT be embedded into final user-facing reports.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, urlencode

import httpx

try:
    from defusedxml import ElementTree as DET  # type: ignore[import-not-found]

    _parse_xml = DET.fromstring
except ImportError:  # pragma: no cover
    from xml.etree import ElementTree as ET

    _parse_xml = ET.fromstring

from deepseek_robin_lite.rate_limit import rate_limited


NCBI_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
CROSSREF_BASE = "https://api.crossref.org/works"
SEMANTIC_SCHOLAR_BASE = "https://api.semanticscholar.org/graph/v1"
UNPAYWALL_BASE = "https://api.unpaywall.org/v2"
EUROPEPMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
BIORXIV_DETAIL = "https://api.biorxiv.org/details/{server}/{doi}"

DEFAULT_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
USER_AGENT_BASE = "deepseek-robin-lite/2.0"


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

    @property
    def primary_id(self) -> str:
        return self.pmid or self.pmcid or self.doi or self.title[:80]

    @property
    def pubmed_url(self) -> str:
        if self.pmid:
            return f"https://pubmed.ncbi.nlm.nih.gov/{self.pmid}/"
        if self.doi:
            return f"https://doi.org/{self.doi}"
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
    with rate_limited(url):
        try:
            with httpx.Client(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
                response = client.get(url, params=params, headers=headers or {})
                if response.status_code >= 400:
                    return None
                return response
        except (httpx.HTTPError, httpx.TimeoutException):
            return None


def _query_digest(query: str, source: str, limit: int) -> str:
    key = f"{source}|{limit}|{query.strip().lower()}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _id_digest(paper: Paper) -> str:
    seed = paper.pmid or paper.pmcid or paper.doi or paper.title.lower()
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]


def _cache_round1(cache_dir: Path, source: str, query: str, limit: int) -> Path:
    sub = cache_dir / "round1_abstracts"
    sub.mkdir(parents=True, exist_ok=True)
    return sub / f"{source}_{_query_digest(query, source, limit)}.json"


def _cache_round2(cache_dir: Path, paper: Paper) -> Path:
    sub = cache_dir / "round2_fulltext"
    sub.mkdir(parents=True, exist_ok=True)
    return sub / f"{_id_digest(paper)}.json"


def _load_json_cache(path: Path) -> Any:
    if not path.exists() or path.stat().st_size == 0:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _save_json_cache(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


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
    """Search PubMed/Crossref/Semantic Scholar concurrently and merge results."""

    cache_dir = Path(cache_dir)
    results: list[Paper] = []
    if use_pubmed:
        results.extend(_pubmed_search(query, limit, cache_dir, email))
    if use_crossref:
        results.extend(_crossref_search(query, limit, cache_dir, email))
    if use_semantic_scholar:
        results.extend(_semantic_scholar_search(query, limit, cache_dir, email))
    return _merge_papers(results)


def _merge_papers(papers: Iterable[Paper]) -> list[Paper]:
    by_key: dict[str, Paper] = {}
    for paper in papers:
        key = (paper.doi.lower() or paper.pmid or paper.title.lower()[:120]).strip()
        if not key:
            continue
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = paper
            continue
        # Merge missing fields preferring PubMed metadata.
        for attr in ("pmid", "pmcid", "doi", "abstract", "title", "journal", "year"):
            if not getattr(existing, attr) and getattr(paper, attr):
                setattr(existing, attr, getattr(paper, attr))
        for attr in ("authors", "mesh_terms", "pub_types"):
            current = list(dict.fromkeys([*getattr(existing, attr), *getattr(paper, attr)]))
            setattr(existing, attr, current)
        if not existing.source_tier and paper.source_tier:
            existing.source_tier = paper.source_tier
    return list(by_key.values())


def _pubmed_search(query: str, limit: int, cache_dir: Path, email: str) -> list[Paper]:
    cache_path = _cache_round1(cache_dir, "pubmed", query, limit)
    cached = _load_json_cache(cache_path)
    if cached is not None:
        return [Paper(**item) for item in cached]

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
        _save_json_cache(cache_path, [])
        return []
    try:
        ids = response.json().get("esearchresult", {}).get("idlist", []) or []
    except json.JSONDecodeError:
        ids = []
    if not ids:
        _save_json_cache(cache_path, [])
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
    _save_json_cache(cache_path, [paper.to_dict() for paper in papers])
    return papers


def _parse_pubmed_xml(xml_text: str) -> list[Paper]:
    try:
        root = _parse_xml(xml_text.encode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    papers: list[Paper] = []
    for article in root.findall(".//PubmedArticle"):
        pmid_el = article.find(".//PMID")
        pmid = (pmid_el.text or "").strip() if pmid_el is not None else ""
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
        doi = ""
        for aid in article.findall(".//ArticleIdList/ArticleId"):
            if aid.attrib.get("IdType") == "doi" and aid.text:
                doi = aid.text.strip()
                break
        pmcid = ""
        for aid in article.findall(".//ArticleIdList/ArticleId"):
            if aid.attrib.get("IdType") == "pmc" and aid.text:
                pmcid = aid.text.strip()
                break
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
            )
        )
    return papers


def _crossref_search(query: str, limit: int, cache_dir: Path, email: str) -> list[Paper]:
    cache_path = _cache_round1(cache_dir, "crossref", query, limit)
    cached = _load_json_cache(cache_path)
    if cached is not None:
        return [Paper(**item) for item in cached]

    select = "DOI,title,container-title,abstract,published,author,subject,type"
    params = {
        "query.bibliographic": query,
        "rows": str(limit),
        "select": select,
        **_politeness_params(email),
    }
    response = _safe_get(
        CROSSREF_BASE,
        params=params,
        headers={"User-Agent": _user_agent(email)},
    )
    if response is None:
        _save_json_cache(cache_path, [])
        return []
    try:
        items = response.json().get("message", {}).get("items", []) or []
    except json.JSONDecodeError:
        items = []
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
            )
        )
    _save_json_cache(cache_path, [paper.to_dict() for paper in papers])
    return papers


def _semantic_scholar_search(query: str, limit: int, cache_dir: Path, email: str) -> list[Paper]:
    cache_path = _cache_round1(cache_dir, "semantic_scholar", query, limit)
    cached = _load_json_cache(cache_path)
    if cached is not None:
        return [Paper(**item) for item in cached]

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
        _save_json_cache(cache_path, [])
        return []
    try:
        data = response.json().get("data", []) or []
    except json.JSONDecodeError:
        data = []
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
    cache_dir = Path(cache_dir)
    cache_path = _cache_round2(cache_dir, paper)
    cached = _load_json_cache(cache_path)
    if cached is not None:
        return FullTextResult(text=cached.get("text", ""), tier=cached.get("tier", "abstract_only"))

    sources = [
        ("pmc_oa", lambda: _try_pmc_oa(paper, email)),
        ("europepmc_fulltext", lambda: _try_europepmc(paper, email)),
        ("unpaywall_pdf", lambda: _try_unpaywall(paper, email)),
        ("biorxiv", lambda: _try_biorxiv(paper, email)),
    ]
    for tier, fn in sources:
        try:
            text = fn()
        except Exception:  # noqa: BLE001 - never let one source break the chain
            text = ""
        if text:
            payload = FullTextResult(text=_truncate(text, max_chars), tier=tier)
            _save_json_cache(cache_path, payload.to_dict())
            return payload

    payload = FullTextResult(text=_truncate(paper.abstract, max_chars), tier="abstract_only")
    _save_json_cache(cache_path, payload.to_dict())
    return payload


def _truncate(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + f"\n\n[...truncated at {max_chars} chars]"


def _try_pmc_oa(paper: Paper, email: str) -> str:
    if not paper.pmcid:
        return ""
    pmcid = paper.pmcid.replace("PMC", "")
    params = {"db": "pmc", "id": pmcid, "retmode": "xml", **_politeness_params(email)}
    response = _safe_get(
        f"{NCBI_BASE}/efetch.fcgi",
        params=params,
        headers={"User-Agent": _user_agent(email)},
    )
    if response is None:
        return ""
    return _extract_nxml_text(response.text)


def _extract_nxml_text(xml_text: str) -> str:
    try:
        root = _parse_xml(xml_text.encode("utf-8"))
    except Exception:  # noqa: BLE001
        return ""
    parts: list[str] = []
    for sec in root.iter():
        tag = sec.tag.rsplit("}", 1)[-1]
        if tag in {"title", "p", "abstract"}:
            text = " ".join("".join(sec.itertext()).split())
            if text and text not in parts:
                parts.append(text)
    return "\n\n".join(parts)


def _try_europepmc(paper: Paper, email: str) -> str:
    source: str
    paper_id: str
    if paper.pmcid:
        source = "PMC"
        paper_id = paper.pmcid if paper.pmcid.startswith("PMC") else f"PMC{paper.pmcid}"
    elif paper.pmid:
        source = "MED"
        paper_id = paper.pmid
    else:
        return ""
    url = f"{EUROPEPMC_BASE}/{source}/{paper_id}/fullTextXML"
    response = _safe_get(url, headers={"User-Agent": _user_agent(email)})
    if response is None:
        return ""
    return _extract_nxml_text(response.text)


def _try_unpaywall(paper: Paper, email: str) -> str:
    if not paper.doi or not email:
        return ""  # Unpaywall requires email and a DOI
    url = f"{UNPAYWALL_BASE}/{quote(paper.doi, safe='')}"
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
    best_oa = payload.get("best_oa_location") or {}
    url_for_pdf = best_oa.get("url_for_pdf") or best_oa.get("url")
    if not url_for_pdf:
        for loc in payload.get("oa_locations", []) or []:
            url_for_pdf = loc.get("url_for_pdf") or loc.get("url")
            if url_for_pdf:
                break
    if not url_for_pdf:
        return ""
    pdf_response = _safe_get(url_for_pdf, headers={"User-Agent": _user_agent(email)})
    if pdf_response is None:
        return ""
    content_type = pdf_response.headers.get("Content-Type", "")
    if "pdf" in content_type.lower() or url_for_pdf.lower().endswith(".pdf"):
        return _extract_pdf_text(pdf_response.content)
    # Some Unpaywall mirrors serve HTML; strip tags.
    return re.sub(r"<[^>]+>", " ", pdf_response.text)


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
    if not paper.doi:
        return ""
    for server in ("biorxiv", "medrxiv"):
        url = BIORXIV_DETAIL.format(server=server, doi=quote(paper.doi, safe=""))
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
        abstract = record.get("abstract") or ""
        jatsxml_url = record.get("jatsxml") or ""
        if jatsxml_url:
            jats = _safe_get(jatsxml_url, headers={"User-Agent": _user_agent(email)})
            if jats is not None and jats.text:
                text = _extract_nxml_text(jats.text)
                if text:
                    return text
        if abstract:
            return abstract
    return ""


# ---------------------------------------------------------------------------
# BM25 / embedding rerank helpers (shared between R1 -> R2 and evidence)
# ---------------------------------------------------------------------------


def rerank_papers(query: str, papers: list[Paper], *, top_k: int) -> list[Paper]:
    """BM25 rerank with an optional embedding lift if available."""

    if not papers:
        return []
    if top_k >= len(papers):
        return papers
    corpus = [
        " ".join(filter(None, [paper.title, paper.abstract, " ".join(paper.mesh_terms)]))
        for paper in papers
    ]
    try:
        from rank_bm25 import BM25Okapi  # type: ignore[import-not-found]

        tokenized_corpus = [_tokenize(doc) for doc in corpus]
        bm25 = BM25Okapi(tokenized_corpus)
        scores = bm25.get_scores(_tokenize(query))
    except ImportError:
        scores = _bag_of_words_scores(query, corpus)
    ranked = sorted(zip(papers, scores), key=lambda pair: pair[1], reverse=True)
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
