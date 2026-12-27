"""Offline regression tests for Falcon evidence, citation filtering and resume."""

from __future__ import annotations

import json

import pytest

from deepseek_robin_lite import falcon
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.doi import DOIRecord, DOIValidator
from deepseek_robin_lite.literature_sources import FullTextResult, Paper
from deepseek_robin_lite.runner import StageCheckpoint


@pytest.fixture
def config(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected retrieval or model call")

    for method in ("call_deepseek", "search_abstracts", "fetch_fulltext"):
        monkeypatch.setattr(falcon, method, unexpected)
    return RobinLiteConfiguration(
        question_goal="Compare sorting methods", falcon_subqueries=2, validate_dois=False,
        falcon_sectioned_report=False, literature_context_chars=1200,
        literature_review_context="Earlier review [P558]", literature_source_context="Earlier source",
    )


def test_disabled_and_dry_run_never_retrieve_or_call_model(tmp_path, config):
    settings = DeepSeekSettings()
    items = [{"candidate": "Median"}]
    config.falcon_subqueries = 0
    assert not falcon.write_candidate_deep_reports(config, settings, None, tmp_path, items)
    assert not list(tmp_path.iterdir())
    config.falcon_subqueries = 1
    settings.dry_run = True
    assert not falcon.write_candidate_deep_reports(config, settings, None, tmp_path, items)
    assert "Dry-run" in items[0]["falcon_report"]


@pytest.mark.parametrize("papers", [[], [Paper(title="Metadata only", pmid="55555")]])
def test_no_usable_evidence_skips_prose_and_checkpoint(tmp_path, config, monkeypatch, papers):
    monkeypatch.setattr(falcon, "search_abstracts", lambda *a, **kw: papers)
    calls = []

    def propose(*args, **kwargs):
        calls.append(args)
        return '{"subqueries":[{"query":"sorting"}]}'

    config.use_fulltext_round2 = False
    monkeypatch.setattr(falcon, "call_deepseek", propose)
    checkpoint = StageCheckpoint(tmp_path / "stage.json")
    items = [{"strategy_name": "Sorting"}]
    rows = falcon.write_assay_deep_reports(
        config, DeepSeekSettings(), None, tmp_path, items, checkpoint=checkpoint, checkpoint_prefix="round",
    )
    assert len(calls) == 1
    assert "No usable retrieved evidence" in items[0]["falcon_report"]
    assert "References" not in items[0]["falcon_report"]
    assert not checkpoint.is_done("round.assay_01")
    assert all(not row["included"] for row in rows)


def test_resolving_doi_with_wrong_title_is_excluded_before_synthesis(tmp_path, config, monkeypatch):
    config.use_fulltext_round2 = False
    config.validate_dois = True
    paper = Paper(title="Sorting algorithms", doi="10.1234/sorting", abstract="Sorting records.")
    monkeypatch.setattr(falcon, "search_abstracts", lambda *a, **kw: [paper])
    monkeypatch.setattr(
        DOIValidator, "validate_many",
        lambda self, dois: [DOIRecord(doi=doi, valid=True, title="Cloud formation") for doi in dois],
    )

    def propose(client, settings, prompt, **kwargs):
        assert not kwargs.get("long_response")
        return '{"subqueries":[{"query":"sorting"}]}'

    monkeypatch.setattr(falcon, "call_deepseek", propose)
    items = [{"candidate": "Indexed"}]
    rows = falcon.write_candidate_deep_reports(config, DeepSeekSettings(), None, tmp_path, items)
    assert len(rows) == 1 and not rows[0]["included"]
    assert rows[0]["status"] == "excluded" and "title" in rows[0]["reason"].lower()
    assert "No usable retrieved evidence" in items[0]["falcon_report"]
    assert paper.doi not in items[0]["falcon_report"]


def test_untraceable_report_has_no_bibliography_or_checkpoint(tmp_path, config, monkeypatch):
    config.use_fulltext_round2 = False
    paper = Paper(title="Sorting algorithms", pmid="55555", abstract="Sorting records.")
    monkeypatch.setattr(falcon, "search_abstracts", lambda *a, **kw: [paper])
    discarded = []
    monkeypatch.setattr(falcon, "discard_cached_response", lambda *a: discarded.append(a[2]))
    answers = iter(['{"subqueries":[{"query":"sorting"}]}', "Review [P1]", "Result [P99]\n"])
    monkeypatch.setattr(falcon, "call_deepseek", lambda *a, **kw: next(answers))
    checkpoint = StageCheckpoint(tmp_path / "stage.json")
    items = [{"candidate": "Indexed"}]
    falcon.write_candidate_deep_reports(
        config, DeepSeekSettings(), None, tmp_path, items, checkpoint=checkpoint, checkpoint_prefix="round",
    )
    report = items[0]["falcon_report"]
    assert "No traceable citation" in report
    assert "References" not in report and "[P99]" not in report
    assert not checkpoint.is_done("round.candidate_01")
    assert discarded == ["Result [P99]\n"]


def test_invalid_subquery_plan_is_not_replayed(tmp_path, config, monkeypatch):
    discarded = []
    monkeypatch.setattr(falcon, "discard_cached_response", lambda *a: discarded.append(a[2]))
    monkeypatch.setattr(falcon, "call_deepseek", lambda *a, **kw: '{"subqueries":[]}\n')
    with pytest.raises(RuntimeError, match="candidate_01"):
        falcon.write_candidate_deep_reports(
            config, DeepSeekSettings(), None, tmp_path, [{"candidate": "Median"}],
        )
    assert discarded == ['{"subqueries":[]}\n']


def test_queries_share_papers_not_citation_scope(tmp_path, config, monkeypatch):
    retrieved, fetched, prompts = [], [], []

    def search(query, **kwargs):
        retrieved.append(query)
        if query == "sorting":
            return [Paper(title="Indexed", pmid="33333", abstract="Sort invariants. " * 200)]
        return [
            Paper(title="Indexed", pmid="33333", doi="10.1234/sort"),
            Paper(title="New", doi="10.1234/new", abstract="New evidence. " * 200),
        ]

    def fulltext(paper, **kwargs):
        fetched.append(paper.title)
        if paper.pmid:
            return FullTextResult(text=paper.abstract, tier="abstract_only")
        return FullTextResult(text="Example full text. " * 200, tier="pmc_oa")

    def call(client, settings, prompt, **kwargs):
        prompts.append(prompt)
        if len(prompts) == 1:
            return '{"subqueries":[{"query":"sorting"},{"query":" SORTING "},{"query":"other"}]}'
        return (
            "Sort invariants [P1]. [P2] PMID:99999 doi:10.1234/wrong [P3]\n"
            "## References\n\nInvented bibliography.\n"
        )

    monkeypatch.setattr(falcon, "search_abstracts", search)
    monkeypatch.setattr(falcon, "fetch_fulltext", fulltext)
    monkeypatch.setattr(falcon, "call_deepseek", call)
    items = [{"candidate": "Median"}]
    rows = falcon.write_candidate_deep_reports(
        config, DeepSeekSettings(), None, tmp_path, items, literature_dir_name="reviews_experimental",
    )
    assert retrieved == ["sorting", "other"]
    assert fetched == ["Indexed", "New"]
    assert len(rows) == 2 and rows[0]["query_indices"] == [1, 2]
    assert rows[1]["query_indices"] == [2]
    assert len(prompts) == 4
    assert all("Earlier review" not in p and "Earlier source" not in p for p in prompts)
    assert "Full-text excerpt" not in prompts[1]
    evidence = prompts[-1].split("=== Retrieved evidence for this candidate ===\n")[1].split("\n===")[0]
    assert len(evidence) <= config.literature_context_chars
    assert evidence.count("Full-text excerpt") == 1
    assert "[P1] Indexed" in evidence and "[P2] New" in evidence
    subreview = (tmp_path / "reviews_experimental/query_1_1_sorting.txt").read_text()
    assert "[P2]" not in subreview and "10.1234/new" not in subreview
    report = items[0]["falcon_report"]
    assert "[P2]" in report and "10.1234/new" in report
    assert "Invented bibliography" not in report and "99999" not in report
    assert "10.1234/wrong" not in report and "[P3]" not in report
    audit_dir = tmp_path / "literature_strategy/citation_audit"
    audit = json.loads((audit_dir / "reviews_experimental_01_report.json").read_text())
    assert "Sort invariants" in audit["citations"][0]["candidate_passage"]
    assert all("evidence_text" not in row for row in audit["rows"])
    assert rows == json.loads((tmp_path / "reviews_experimental/audit.json").read_text())


def test_checkpoint_retries_failed_item_and_rebuilds_audit(tmp_path, config, monkeypatch):
    config.falcon_sectioned_report = True
    config.use_fulltext_round2 = False
    monkeypatch.setattr(falcon, "ASSAY_REPORT_SECTIONS", [("Review", "write the review")])
    calls = []

    def call(client, settings, prompt, **kwargs):
        calls.append(prompt)
        if not kwargs.get("long_response"):
            return '{"subqueries":[{"query":"sorting"}]}'
        if len(calls) == 3:
            raise TimeoutError("private error text")
        return "Summary [P1]"

    monkeypatch.setattr(falcon, "call_deepseek", call)
    monkeypatch.setattr(
        falcon, "search_abstracts",
        lambda *a, **kw: [Paper(title="Indexed", pmid="33333", abstract="Sort invariants")],
    )
    checkpoint = StageCheckpoint(tmp_path / "stage.json")
    items = [{"strategy_name": "First"}, {"strategy_name": "Second"}]

    def run():
        return falcon.write_assay_deep_reports(
            config, DeepSeekSettings(), None, tmp_path, items,
            checkpoint=checkpoint, checkpoint_prefix="round",
        )

    with pytest.raises(RuntimeError, match="assay_01"):
        run()
    assert not checkpoint.is_done("round.assay_01")
    assert checkpoint.is_done("round.assay_02")
    failed = next(tmp_path.rglob("*_FAILED.md"))
    assert "private error text" not in failed.read_text()
    assert len(calls) == 6
    resumed = run()
    assert len(calls) == 9 and not failed.exists()
    assert [row["assay_index"] for row in resumed] == [1, 2]
    assert run() == resumed and len(calls) == 9
    (tmp_path / "experimental_assay_literature_reviews/audit.json").write_text("[]")
    assert run() == resumed and len(calls) == 9
    assert json.loads((tmp_path / "experimental_assay_literature_reviews/audit.json").read_text()) == resumed
    next(tmp_path.rglob("assay_01_First.md")).write_text("corrupt")
    assert run() == resumed and len(calls) == 12
