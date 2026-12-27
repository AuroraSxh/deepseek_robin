"""Offline checks of both structured generation stages, including interrupted runs."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deepseek_robin_lite import assays, candidates
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration


@pytest.fixture(params=["candidate", "assay"])
def stage(request, tmp_path, monkeypatch):
    kind = request.param
    config = RobinLiteConfiguration(
        question_goal="Compare A and B",
        candidate_count=2, assay_count=2, detailed_candidate_count=2, detailed_assay_count=2,
    )
    settings = DeepSeekSettings()
    if kind == "candidate":
        module, generate, args = candidates, candidates.generate_candidates, ()
        name, hypothesis = "candidate", "hypothesis"
    else:
        module, generate, args = assays, assays.generate_assays, ("prior context",)
        name, hypothesis = "strategy_name", "hypothesis_tested"

    call = Mock()
    monkeypatch.setattr(module, "call_deepseek", call)

    def row(value, statement="Example", **fields):
        return {name: value, hypothesis: statement, **fields}

    def run(*replies, **kwargs):
        call.reset_mock()
        call.side_effect = replies
        return generate(config, settings, None, tmp_path, *args, **kwargs)

    base = tmp_path / f"{kind}_hypotheses"
    return SimpleNamespace(
        run=run, call=call, kind=kind, name=name, row=row, config=config, settings=settings,
        raw=base / f"{kind}_generation_raw.json", detailed=base / "detailed",
        failure=base / f"{kind}_generation_failure.txt",
    )


def test_validate_before_applying_budget(stage):
    rows = [
        stage.row(None), stage.row(["bad"]), stage.row("   "), stage.row("bad", False),
        stage.row("  Alpha \t X  ", "A | B\nC", reasoning=None, detailed_report="spoofed"),
        stage.row("alpha x"), stage.row("Beta", feedback_link="prior update"), stage.row("extra"),
    ]
    setattr(stage.config, f"detailed_{stage.kind}_count", 1)
    result = stage.run(json.dumps({stage.kind + "s": rows}), "Detail A")
    first, second = result["items"]
    assert first == stage.row("Alpha X", "A | B\nC", detailed_report="Detail A")
    assert second == stage.row("Beta", feedback_link="prior update")
    assert "generation index" in result["summary"] and "rank" not in result["summary"]
    assert r"A \| B C" in result["summary"]
    assert stage.call.call_count == 2


def test_invalid_response_does_not_poison_resume(stage):
    with pytest.raises(ValueError):
        stage.run(json.dumps(stage.row("A", "")) + '\n{"truncated": "')
    assert not stage.raw.exists()
    assert stage.failure.exists()
    assert not stage.call.call_args.args[1].cache_enabled
    raw = json.dumps(stage.row("A")) + '\n{"truncated": "'
    assert stage.run(raw, "A")["details"] == "A"
    assert not stage.failure.exists()
    assert stage.settings.cache_enabled
    stage.raw.write_text("not JSON", encoding="utf-8")
    assert stage.run(raw)["details"] == "A"
    assert stage.call.call_count == 1


def test_real_run_rejects_dry_placeholders(stage):
    with pytest.raises(ValueError):
        stage.run(json.dumps(stage.row(f"DryRun{stage.kind.title()}1")))
    assert not stage.raw.exists()
    with pytest.raises(RuntimeError):
        stage.run(json.dumps(stage.row("A")), f"# Dry-run {stage.kind} report")
    assert stage.run("Actual")["details"] == "Actual"
    assert stage.call.call_count == 1


@pytest.mark.parametrize("failure", [TimeoutError("private text"), "  ", "# {kind} detail unavailable"])
def test_resume_retries_only_failed_report_in_original_order(stage, failure):
    if isinstance(failure, str):
        failure = failure.format(kind=stage.kind.title())
    raw = json.dumps([stage.row("A"), stage.row("B")])
    with pytest.raises(RuntimeError, match="detail reports failed"):
        stage.run(raw, failure, "Report B")
    assert [p.name for p in stage.detailed.glob("*.md")] == [f"{stage.kind}_02_B.md"]
    error, = stage.detailed.glob("*.failure.txt")
    assert "private text" not in error.read_text(encoding="utf-8")
    result = stage.run("Report A")
    assert not error.exists()
    assert stage.call.call_count == 1
    assert result["details"] == "Report A\n\nReport B"
    assert [item["detailed_report"] for item in result["items"]] == ["Report A", "Report B"]
    assert stage.run() == result
    assert stage.call.call_count == 0


def test_cache_bound_to_prompt_model_mode_and_file(stage):
    raw = json.dumps(stage.row("A"))
    stage.settings.dry_run = True
    stage.run(raw, "Dry only")
    stage.settings.dry_run = False
    assert stage.run(raw, "Actual")["details"] == "Actual"
    stage.settings.model = "another-model"
    assert stage.run(raw, "Second")["details"] == "Second"
    raw = json.dumps(stage.row("A", "Changed"))
    assert stage.run(raw, "Third", prompt_override="Changed")["details"] == "Third"
    report, = stage.detailed.glob("*.md")
    report.write_text("tampered", encoding="utf-8")
    assert stage.run("Fourth", prompt_override="Changed")["details"] == "Fourth"
    assert stage.call.call_count == 1


def test_unverified_citations_removed_before_detail_and_preserved_in_audit(stage, tmp_path):
    raw = json.dumps(stage.row("A", "Claim [P404]", reasoning="DOI: 10.1000/absent"))
    result = stage.run(raw, "Detail PMID: 123456", suffix="_second")
    assert "10.1000/absent" not in stage.call.call_args.args[2]
    assert "10.1000/absent" not in str(result)
    assert "[P404]" not in result["summary"]
    assert "123456" not in result["details"]
    assert stage.run(suffix="_second") == result
    assert stage.call.call_count == 0
    audits = tmp_path / "literature_strategy" / "citation_audit"
    assert (audits / f"{stage.kind}_summary_second.json").exists()
    audit = audits / f"{stage.kind}_detail_second_01.json"
    assert json.loads(audit.read_text(encoding="utf-8"))["removed"][0]["kind"] == "PMID"


def test_interrupt_propagates_without_running_more_calls(stage):
    raw = json.dumps([stage.row("A"), stage.row("B")])
    with pytest.raises(KeyboardInterrupt):
        stage.run(raw, KeyboardInterrupt())
    assert stage.call.call_count == 2
