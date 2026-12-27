"""Offline regression tests for identifier, integrity, and evidence-tier decisions."""

from __future__ import annotations

import os

import httpx
import pytest

from deepseek_robin_lite import literature_sources as ls
from deepseek_robin_lite.literature_sources import Paper


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected network request")

    monkeypatch.setattr(httpx.Client, "get", unexpected)


def test_merge_can_bridge_sources_without_changing_inputs():
    pubmed = Paper(pmid="1234", title="Canonical", source_tier="pubmed")
    crossref = Paper(doi="https://doi.org/10.1234/ABC", title="Alternative", source_tier="crossref")
    bridge = Paper(pmid="1234", doi="10.1234/abc", pmcid="44", source_tier="semantic_scholar")
    more = Paper(pmcid="PMC44", abstract="Retrieved text")
    merged, = ls.merge_papers([crossref, pubmed, bridge, more])
    assert merged.title == "Canonical"
    assert merged.abstract == "Retrieved text"
    assert merged.sources == ["pubmed", "crossref", "semantic_scholar"]
    assert ls.paper_keys(merged) == {"doi:10.1234/abc", "pmid:1234", "pmcid:PMC44"}
    assert not pubmed.doi and not crossref.pmid


def test_conflict_does_not_import_different_article(capsys):
    papers = [
        Paper(pmid="11", doi="10.1234/a", title="A"),
        Paper(pmid="11", doi="10.1234/b", abstract="Wrong"),
        Paper(pmid="12", doi="10.1234/b", title="A"),
    ]
    merged = ls.merge_papers(papers)
    assert len(merged) == 2
    assert not any(p.abstract for p in merged)
    assert "conflicting identifiers" in capsys.readouterr().err


def test_pubmed_ignores_identifiers_in_references_and_observes_notice(capsys):
    parsed = ls._parse_pubmed_xml("""
        <PubmedArticleSet>
          <PubmedArticle>
            <MedlineCitation>
              <PMID>1234</PMID>
              <Article><ELocationID EIdType="doi" ValidYN="N">10.1234/invalid</ELocationID></Article>
              <CommentsCorrectionsList>
                <CommentsCorrections RefType="RetractionOf"><PMID>4567</PMID></CommentsCorrections>
              </CommentsCorrectionsList>
            </MedlineCitation>
            <PubmedData><ReferenceList><Reference><ArticleIdList>
              <ArticleId IdType="doi">10.1234/unrelated</ArticleId>
              <ArticleId IdType="pmc">PMC111</ArticleId>
            </ArticleIdList></Reference></ReferenceList></PubmedData>
          </PubmedArticle>
        </PubmedArticleSet>
    """)
    assert not parsed[0].doi and not parsed[0].pmcid
    assert ls.merge_papers([Paper(pmid="4567"), *parsed]) == []
    errors = capsys.readouterr().err
    assert "retraction" in errors and "4567" in errors and "1234" in errors


def test_integrity_flags_and_notice_targets_apply_across_providers(tmp_path, monkeypatch, capsys):
    items = [
        {"DOI": "10.1234/notice", "update-to": [{"DOI": "10.1234/orig", "type": "retraction"}]},
        {"DOI": "10.1234/other", "updated-by": [{"type": "withdrawal"}]},
        {"DOI": "10.1234/concern", "updated-by": [{"type": "expression-of-concern"}]},
        {"DOI": "10.1234/corr", "updated-by": [{"type": "correction"}]},
    ]

    def get(url, *, params, headers):
        if url == ls.CROSSREF_BASE:
            assert params["mailto"] == "me@example.org"
            assert "tool" not in params and "email" not in params
            assert {"type:journal-article", "type:posted-content"} <= set(params["filter"].split(","))
            assert {"updated-by", "update-to"} <= set(params["select"].split(","))
            return httpx.Response(200, json={"message": {"items": items}})
        assert url.startswith(ls.SEMANTIC_SCHOLAR_BASE)
        return httpx.Response(200, json={"data": [{"externalIds": {"DOI": "10.1234/ORIG"}}]})

    monkeypatch.setattr(ls, "_safe_get", get)
    for _ in range(2):  # The same exclusion policy must apply to cached metadata.
        result = ls.search_abstracts("query", cache_dir=tmp_path, email="me@example.org", use_pubmed=False)
        assert {p.doi: p.integrity_flags for p in result} == {
            "10.1234/corr": [],
            "10.1234/concern": ["expression-of-concern"],
        }
    errors = capsys.readouterr().err
    assert "withdrawal" in errors and "10.1234/orig" in errors


def test_failed_and_stale_searches_are_retried(tmp_path, monkeypatch, capsys):
    def record(doi):
        return httpx.Response(200, json={"message": {"items": [{"DOI": doi}]}})

    replies = iter([None, httpx.Response(200, text="not JSON"), record("10.1234/old"), record("10.1234/new")])
    monkeypatch.setattr(ls, "_safe_get", lambda *args, **kwargs: next(replies))

    def query():
        return ls.search_abstracts("private", cache_dir=tmp_path, use_pubmed=False, use_semantic_scholar=False)

    assert not query()
    assert not query()
    assert "invalid response" in capsys.readouterr().err
    assert query()[0].doi == "10.1234/old"
    path = next(tmp_path.rglob("*.json"))
    os.utime(path, times=(1, 1))
    assert query()[0].doi == "10.1234/new"


def test_http_warnings_do_not_disclose_query_or_email(monkeypatch, capsys):
    monkeypatch.setattr(httpx.Client, "get", lambda *args, **kwargs: httpx.Response(429))
    assert ls._safe_get("https://example.org/path?email=private", params={"query": "private"}) is None
    warning = capsys.readouterr().err
    assert "example.org HTTP 429" in warning and "private" not in warning


def test_abstract_or_wrong_article_xml_never_counts_as_full_text():
    article = """<article><front><article-meta>
      <article-id pub-id-type="doi">10.1234/abc</article-id>
      <abstract><p>Summary</p></abstract>
    </article-meta></front>{}</article>"""
    assert ls._extract_nxml_text(article.format("")) == ""
    body = article.format("<body><sec><p>Result</p></sec></body>")
    assert ls._extract_nxml_text(body, Paper(doi="10.1234/xyz")) == ""
    assert ls._extract_nxml_text(body, Paper(doi="10.1234/ABC")) == "Result"


def test_fulltext_does_not_cache_failure_or_ignore_excerpt_limit(tmp_path, monkeypatch):
    paper = Paper(pmcid="PMC11", abstract="Summary")
    monkeypatch.setattr(ls, "_safe_get", lambda *args, **kwargs: None)
    assert ls.fetch_fulltext(paper, cache_dir=tmp_path).tier == "abstract_only"

    def get(url, **kwargs):
        if url.startswith(ls.NCBI_BASE):
            return None
        assert url == f"{ls.EUROPEPMC_BASE}/PMC11/fullTextXML"
        return httpx.Response(200, text="<article><body><p>" + "data " * 50 + "</p></body></article>")

    monkeypatch.setattr(ls, "_safe_get", get)
    short = ls.fetch_fulltext(paper, cache_dir=tmp_path, max_chars=25)
    assert short.tier == "europepmc_fulltext" and len(short.text) <= 25
    longer = ls.fetch_fulltext(paper, cache_dir=tmp_path, max_chars=100)
    assert 25 < len(longer.text) <= 100
    monkeypatch.setattr(ls, "_safe_get", lambda *a, **kw: pytest.fail("cache miss"))
    assert ls.fetch_fulltext(paper, cache_dir=tmp_path, max_chars=25) == short


def test_unpaywall_pdf_signature_required(tmp_path, monkeypatch):
    replies = iter([b"<html>Login</html>", b"%PDF-1.4"])

    def get(url, **kwargs):
        if url.startswith(ls.UNPAYWALL_BASE):
            return httpx.Response(200, json={"best_oa_location": {"url_for_pdf": "https://example.org/1.pdf"}})
        return httpx.Response(200, content=next(replies), headers={"Content-Type": "application/pdf"})

    monkeypatch.setattr(ls, "_safe_get", get)
    monkeypatch.setattr(ls, "_extract_pdf_text", lambda _: "Body")
    paper = Paper(doi="10.1234/1")
    assert ls.fetch_fulltext(paper, email="me@example.org", cache_dir=tmp_path).tier == "metadata_only"
    assert ls.fetch_fulltext(paper, email="me@example.org", cache_dir=tmp_path).tier == "unpaywall_pdf"


def test_preprint_abstract_is_not_full_text(tmp_path, monkeypatch):
    paper = Paper(doi="10.1101/test", abstract="Summary")
    reply = httpx.Response(200, json={"collection": [{"doi": paper.doi, "abstract": "Other summary"}]})
    monkeypatch.setattr(ls, "_safe_get", lambda *args, **kwargs: reply)
    result = ls.fetch_fulltext(paper, cache_dir=tmp_path)
    assert result.tier == "abstract_only"
    assert result.text == "Summary"


def test_rerank_small_and_empty_corpora():
    papers = [Paper(title="Other"), Paper(title="Relevant")]
    assert ls.rerank_papers("relevant", papers, top_k=2)[0].title == "Relevant"
    assert ls.rerank_papers("relevant", papers, top_k=0) == []
    assert len(ls.rerank_papers("test", [Paper(), Paper(), Paper()], top_k=1)) == 1
