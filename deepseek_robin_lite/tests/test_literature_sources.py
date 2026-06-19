"""Tests for ``literature_sources`` Round 1 parsing and Round 2 fallback chain."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import deepseek_robin_lite.literature_sources as ls
from deepseek_robin_lite.literature_sources import Paper, fetch_fulltext, search_abstracts


PUBMED_ESEARCH_JSON = {
    "esearchresult": {"idlist": ["12345"]},
}

PUBMED_EFETCH_XML = """<?xml version="1.0"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>12345</PMID>
      <Article>
        <Journal>
          <Title>Mock Journal</Title>
          <JournalIssue>
            <PubDate><Year>2024</Year></PubDate>
          </JournalIssue>
        </Journal>
        <ArticleTitle>A Mock Paper Title</ArticleTitle>
        <Abstract>
          <AbstractText Label="BACKGROUND">Mock background.</AbstractText>
          <AbstractText>Body text.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author><LastName>Smith</LastName><Initials>JR</Initials></Author>
        </AuthorList>
        <PublicationTypeList>
          <PublicationType>Journal Article</PublicationType>
        </PublicationTypeList>
      </Article>
      <MeshHeadingList>
        <MeshHeading><DescriptorName>Mitophagy</DescriptorName></MeshHeading>
      </MeshHeadingList>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="pubmed">12345</ArticleId>
        <ArticleId IdType="doi">10.0001/mock.2024</ArticleId>
        <ArticleId IdType="pmc">PMC9999</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""

CROSSREF_JSON = {
    "message": {
        "items": [
            {
                "DOI": "10.0002/mock.2024",
                "title": ["Crossref Mock Title"],
                "container-title": ["Crossref Journal"],
                "abstract": "<jats:p>Abstract from Crossref</jats:p>",
                "published": {"date-parts": [[2024]]},
                "author": [{"family": "Doe", "given": "Jane"}],
                "type": "journal-article",
            }
        ]
    }
}

SEMANTIC_SCHOLAR_JSON = {
    "data": [
        {
            "title": "S2 Paper",
            "abstract": "S2 abstract.",
            "year": 2023,
            "venue": "Conf",
            "authors": [{"name": "Author One"}],
            "externalIds": {"PubMed": "98765", "DOI": "10.0003/s2.2023"},
        }
    ]
}


class FakeResponse:
    def __init__(self, *, status_code=200, payload=None, text=None, headers=None, content=b""):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else (json.dumps(payload) if payload is not None else "")
        self.headers = headers or {}
        self.content = content

    def json(self):
        if self._payload is not None:
            return self._payload
        return json.loads(self.text)


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(ls, "rate_limited", _noop_context)
    yield tmp_path


def _noop_context(_url):
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        yield

    return _cm()


def _setup_round1_responses(monkeypatch):
    calls = []

    def fake_get(url, params=None, headers=None):
        calls.append((url, dict(params or {})))
        if "esearch.fcgi" in url:
            return FakeResponse(payload=PUBMED_ESEARCH_JSON)
        if "efetch.fcgi" in url:
            return FakeResponse(text=PUBMED_EFETCH_XML)
        if "api.crossref.org" in url:
            return FakeResponse(payload=CROSSREF_JSON)
        if "api.semanticscholar.org" in url:
            return FakeResponse(payload=SEMANTIC_SCHOLAR_JSON)
        return FakeResponse(status_code=404, text="")

    monkeypatch.setattr(ls, "_safe_get", fake_get)
    return calls


def test_search_abstracts_merges_three_sources(tmp_path, monkeypatch):
    _setup_round1_responses(monkeypatch)
    papers = search_abstracts(
        "mitophagy macular degeneration",
        limit=5,
        cache_dir=tmp_path,
        email="researcher@example.org",
    )
    titles = {paper.title for paper in papers}
    assert "A Mock Paper Title" in titles
    assert "Crossref Mock Title" in titles
    assert "S2 Paper" in titles
    pubmed_paper = next(paper for paper in papers if paper.pmid == "12345")
    assert pubmed_paper.doi == "10.0001/mock.2024"
    assert "Mitophagy" in pubmed_paper.mesh_terms
    assert pubmed_paper.source_tier == "pubmed"


def test_search_abstracts_uses_cache(tmp_path, monkeypatch):
    calls = _setup_round1_responses(monkeypatch)
    search_abstracts("a", limit=5, cache_dir=tmp_path, email="x@example.org")
    first_count = len(calls)
    search_abstracts("a", limit=5, cache_dir=tmp_path, email="x@example.org")
    assert len(calls) == first_count, "second invocation must hit the cache"


def test_fetch_fulltext_falls_back_to_abstract(tmp_path, monkeypatch):
    monkeypatch.setattr(ls, "_safe_get", lambda *args, **kwargs: None)
    paper = Paper(title="Untraceable Paper", abstract="Only an abstract was available.")
    result = fetch_fulltext(paper, cache_dir=tmp_path, email="x@example.org")
    assert result.tier == "abstract_only"
    assert "Only an abstract" in result.text


def test_fetch_fulltext_uses_europepmc_when_pmc_oa_empty(tmp_path, monkeypatch):
    def fake_get(url, params=None, headers=None):
        if "efetch.fcgi" in url:
            return None  # PMC OA returns nothing
        if "ebi.ac.uk/europepmc" in url:
            return FakeResponse(text="<article><p>EuropePMC full text body.</p></article>")
        return None

    monkeypatch.setattr(ls, "_safe_get", fake_get)
    paper = Paper(pmcid="PMC1234", doi="10.0001/test")
    result = fetch_fulltext(paper, cache_dir=tmp_path, email="x@example.org")
    assert result.tier == "europepmc_fulltext"
    assert "EuropePMC full text body" in result.text


def test_fetch_fulltext_unpaywall_chain(tmp_path, monkeypatch):
    def fake_get(url, params=None, headers=None):
        if "europepmc.org" in url:
            return None
        if "api.unpaywall.org" in url:
            return FakeResponse(
                payload={
                    "best_oa_location": {"url_for_pdf": None, "url": "https://example.org/paper.html"}
                }
            )
        if url == "https://example.org/paper.html":
            return FakeResponse(text="<html><body><p>HTML body</p></body></html>", headers={"Content-Type": "text/html"})
        return None

    monkeypatch.setattr(ls, "_safe_get", fake_get)
    paper = Paper(doi="10.0004/test")
    result = fetch_fulltext(paper, cache_dir=tmp_path, email="x@example.org")
    assert result.tier == "unpaywall_pdf"
    assert "HTML body" in result.text
