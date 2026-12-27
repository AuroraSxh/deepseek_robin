"""Offline checks for retrieval, evidence eligibility and scoped review citations."""

import csv
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deepseek_robin_lite import literature as lit, llm
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.doi import DOIRecord, DOIValidator
from deepseek_robin_lite.literature_sources import FullTextResult, Paper


@pytest.fixture(autouse=True)
def no_services(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected model or literature service call")

    for name in ("search_abstracts", "fetch_fulltext", "call_deepseek", "call_deepseek_many"):
        monkeypatch.setattr(lit, name, forbidden)
    monkeypatch.setattr(DOIValidator, "validate_many", forbidden)


@pytest.fixture
def config():
    return RobinLiteConfiguration(
        question_goal="Review evidence", literature_query_count=2,
        use_fulltext_round2=False, literature_context_chars=1000,
    )


def _plan(monkeypatch, *terms):
    plan = json.dumps({"queries": [{"query": term} for term in terms]})
    monkeypatch.setattr(lit, "call_deepseek", lambda *args: plan)


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _rows(directory):
    with (directory / "source_tier_audit.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_dry_run_has_no_network_calls(config, tmp_path):
    config.literature_query_count = 9
    result = lit.generate_literature_reviews(config, DeepSeekSettings(dry_run=True), None, tmp_path)
    assert len(result["queries"]) == 9
    assert all("Dry-run" in review for review in result["reviews"])
    assert _json(tmp_path / "literature_strategy" / "source_registry.json") == []


@pytest.mark.parametrize("raw", [
    "not JSON", '{"queries":[{"query":"unfinished', '{"queries":[{"query":null},{"query":"  "}]}',
])
def test_bad_plan_never_runs_real_search_with_a_dry_query(monkeypatch, config, tmp_path, raw):
    monkeypatch.setattr(lit, "call_deepseek", lambda *args: raw)
    with pytest.raises(ValueError):
        lit.generate_literature_reviews(config, DeepSeekSettings(), None, tmp_path)


def test_scoped_labels_strict_title_check_and_bounded_excerpts(monkeypatch, config, tmp_path):
    _plan(monkeypatch, " First   query ", "first QUERY", "Second", "Ignored")
    config.use_fulltext_round2 = True
    directory = tmp_path / "literature_strategy"
    prompts = []
    papers = {
        "First query": [
            Paper(title="First query evidence", doi="10.1000/first", abstract="Outcome A. " * 500),
            Paper(title="Invalid work", doi="10.1000/wrong", abstract="Must not leak."),
        ],
        "Second": [Paper(title="Second evidence", doi="10.1000/second", abstract="Outcome B.")],
    }
    monkeypatch.setattr(lit, "search_abstracts", lambda q, **kw: papers[q])
    monkeypatch.setattr(lit, "fetch_fulltext", lambda *a, **kw: FullTextResult(
        "Detailed results. " * 500, "pmc_oa",
    ))
    titles = {"10.1000/first": "First query evidence", "10.1000/second": "Second evidence",
              "10.1000/wrong": "Different article entirely"}
    monkeypatch.setattr(DOIValidator, "validate_many", lambda self, dois: [
        DOIRecord(d, True, title=titles[d]) for d in dois
    ])

    def generate(client, settings, batch):
        prompts.extend(batch)
        return ["Outcome A [p1]. [P2] 10.1000/wrong PMID:9988123", "Outcome B [P1]."]

    monkeypatch.setattr(lit, "call_deepseek_many", generate)
    result = lit.generate_literature_reviews(config, DeepSeekSettings(), None, tmp_path)
    assert [q["query"] for q in result["queries"]] == ["First query", "Second"]
    assert len(prompts) == 2
    assert "Must not leak" not in prompts[0]
    assert "Detailed results" in prompts[0] and "Outcome A" in prompts[0]
    assert "Outcome A. " * 100 not in prompts[0]
    assert "10.1000/wrong" not in result["context"] and "9988123" not in result["context"]
    assert "[Q1:P1]" in config.literature_review_context
    assert "[Q2:P1]" in config.literature_review_context
    assert len(config.literature_review_context) <= config.literature_context_chars
    assert "10.1000/first" in config.literature_source_context
    assert "10.1000/second" in config.literature_source_context
    registry = _json(directory / "source_registry.json")
    assert [row["label"] for row in registry] == ["Q1:P1", "Q2:P1"]
    assert "evidence_text" not in registry[0]
    assert "Outcome" in _json(directory / "citation_audit" / "query_01.json")["citations"][0]["candidate_passage"]
    assert len(list((directory / "fulltext_excerpts").glob("*.txt"))) == 3
    assert len(list((directory / "abstracts").glob("*.json"))) == 2
    assert "differs" in _rows(directory)[1]["reason"]
    assert len(_json(directory / "doi_validation_report.json")) == 3
    assert "10.1000/wrong" not in (directory / "verified_references.md").read_text()


def test_metadata_is_not_evidence(monkeypatch, config, tmp_path):
    _plan(monkeypatch, "No text")
    config.validate_dois = False
    monkeypatch.setattr(lit, "search_abstracts", lambda *a, **kw: [
        Paper(title="No abstract", pmid="123456"),
    ])
    with pytest.raises(RuntimeError, match="No usable literature"):
        lit.generate_literature_reviews(config, DeepSeekSettings(), None, tmp_path)
    assert _rows(tmp_path / "literature_strategy")[0]["tier"] == "metadata_only"


def test_missing_query_keeps_position_and_does_not_use_old_files(monkeypatch, config, tmp_path):
    _plan(monkeypatch, "Empty", "Only")
    config.validate_dois = False
    path = tmp_path / "literature_strategy" / "pseudo_reviews" / "query_02_Only.md"
    path.parent.mkdir(parents=True)
    path.write_text("Stale review")
    monkeypatch.setattr(lit, "search_abstracts", lambda query, **kw: [] if query == "Empty" else [
        Paper(title="Only paper", abstract="A result", pmid="123456"),
    ])
    monkeypatch.setattr(lit, "call_deepseek_many", lambda *a: ["Result [P1]."])
    result = lit.generate_literature_reviews(config, DeepSeekSettings(), None, tmp_path)
    assert "skipped" in result["reviews"][0]
    assert "Result [Q2:P1]." == result["reviews"][1]
    assert path.read_text() == "Result [P1]."


@pytest.mark.parametrize("text,reason", [
    ("[DeepSeek failure] error", "generation failed"),
    ("Untraceable [P999]", "traceable citations"),
])
def test_batch_error_or_untraceable_review_fails_closed(monkeypatch, config, tmp_path, text, reason):
    _plan(monkeypatch, "Evidence")
    config.validate_dois = False
    monkeypatch.setattr(lit, "search_abstracts", lambda *a, **kw: [
        Paper(title="A paper", abstract="A result", pmid="123456"),
    ])
    monkeypatch.setattr(lit, "call_deepseek_many", lambda *a: [text])
    with pytest.raises(RuntimeError, match=reason):
        lit.generate_literature_reviews(config, DeepSeekSettings(), None, tmp_path)


def test_independent_pubmed_fallback_cannot_cite_unresolved_doi(monkeypatch, config, tmp_path):
    _plan(monkeypatch, "A", "B")
    monkeypatch.setattr(lit, "search_abstracts", lambda *a, **kw: [
        Paper(title="A study", abstract="Example evidence", pmid="54321", doi="10.1000/missing",
              sources=["pubmed"]),
    ])
    monkeypatch.setattr(DOIValidator, "validate_many", lambda self, dois: [
        DOIRecord(d, False, error="Crossref HTTP 503") for d in dois
    ])

    def generate(client, settings, batch):
        assert all("10.1000/missing" not in prompt for prompt in batch)
        return ["A result [P1] PMID:54321 10.1000/missing"] * len(batch)

    monkeypatch.setattr(lit, "call_deepseek_many", generate)
    result = lit.generate_literature_reviews(config, DeepSeekSettings(), None, tmp_path)
    directory = tmp_path / "literature_strategy"
    assert "10.1000/missing" not in result["context"]
    assert "[Q2:P1] PMID:54321" in config.literature_source_context
    assert len(_json(directory / "doi_validation_report.json")) == 1
    assert {row["doi"] for row in _json(directory / "source_registry.json")} == {""}
    assert {row["status"] for row in _rows(directory)} == {"pubmed_only"}


def test_usable_abstract_and_short_cited_sentences_take_priority(monkeypatch, config, tmp_path):
    _plan(monkeypatch, "Highest", "Other")
    config.validate_dois = False
    config.literature_round2_topk = 1
    monkeypatch.setattr(lit, "search_abstracts", lambda *a, **kw: [
        Paper(title="Highest other", pmid="123456"),
        Paper(title="A study", pmid="987654", abstract="Accessible evidence."),
    ])
    reviews = ["Introduction. " * 120 + "Observed evidence [P1]."] * 2
    monkeypatch.setattr(lit, "call_deepseek_many", lambda *a: reviews)
    lit.generate_literature_reviews(config, DeepSeekSettings(), None, tmp_path)
    assert "[Q1:P1]" in config.literature_review_context
    assert "[Q2:P1]" in config.literature_review_context
    assert len(config.literature_review_context) <= 1000
    assert "987654" in config.literature_source_context
    assert "123456" not in config.literature_source_context


def test_resume_replaces_only_invalid_outputs_without_automatic_retry(monkeypatch, config, tmp_path):
    config.validate_dois = False
    settings = DeepSeekSettings(cache_dir=tmp_path / "cache")
    monkeypatch.setattr(lit, "call_deepseek", llm.call_deepseek)
    monkeypatch.setattr(lit, "call_deepseek_many", llm.call_deepseek_many)
    monkeypatch.setattr(lit, "search_abstracts", lambda *a, **kw: [
        Paper(title="Matched", pmid="123456", abstract="A result."),
    ])
    client = Mock()
    replies = ["unparseable\r\n", '{"queries":[{"query":"Valid"}]}', "Unknown [P3]\n", "Result [P1]"]
    client.chat.completions.create.side_effect = [
        SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=text), finish_reason="stop",
        )]) for text in replies
    ]
    llm.reset_metrics()
    with pytest.raises(ValueError):
        lit.generate_literature_reviews(config, settings, client, tmp_path)
    assert client.chat.completions.create.call_count == 1
    with pytest.raises(RuntimeError, match="traceable citations"):
        lit.generate_literature_reviews(config, settings, client, tmp_path)
    assert client.chat.completions.create.call_count == 3
    result = lit.generate_literature_reviews(config, settings, client, tmp_path)
    assert result["reviews"] == ["Result [Q1:P1]"]
    lit.generate_literature_reviews(config, settings, client, tmp_path)
    assert client.chat.completions.create.call_count == 4
    llm.reset_metrics()


def test_cache_discard_checks_exact_prompt_system_and_response(tmp_path):
    settings = DeepSeekSettings(cache_dir=tmp_path / "cache")
    path = llm._cache_path(settings, "query", "custom")
    llm._atomic_write(path, "current\r\n")
    assert not llm.discard_cached_response(settings, "query", "current\r\n")
    assert not llm.discard_cached_response(settings, "other", "current\r\n", system_prompt="custom")
    assert not llm.discard_cached_response(settings, "query", "current\n", system_prompt="custom")
    assert path.exists()
    assert llm.discard_cached_response(settings, "query", "current\r\n", system_prompt="custom")
    assert not path.exists()
