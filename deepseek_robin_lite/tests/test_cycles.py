"""Exercise cycle boundaries with the real offline workflow and isolated inputs."""

import json

import pytest

from deepseek_robin_lite import runner
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.utils import load_runs_index, read_run_id


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def options(tmp_path, monkeypatch):
    monkeypatch.setenv("QODER_HOME", str(tmp_path / "absent"))
    config = RobinLiteConfiguration(
        question_goal="Review reporting quality",
        output_base_dir=tmp_path,
        candidate_count=2, assay_count=2, literature_query_count=1,
        detailed_candidate_count=1, detailed_assay_count=1,
        ranking_pair_count=1, falcon_subqueries=0,
    )
    settings = DeepSeekSettings(model="kimi", dry_run=True, max_tokens=2222, max_concurrent_requests=1)
    return config, settings


def test_failed_cycle_requires_same_inputs_and_model(options, tmp_path, monkeypatch):
    config, settings = options
    source = tmp_path / "notes.txt"
    source.write_text("first")
    config.supplemental_file_paths = [str(source)]
    paths = []

    def fail(**kwargs):
        raise RuntimeError("sensitive user input")

    with monkeypatch.context() as patch:
        patch.setattr(runner, "_run_one_cycle", fail)
        with pytest.raises(RuntimeError):
            runner.run_robin_lite(config, settings, on_run_dir=paths.append)
    run, = paths
    cycle = run / "cycle_1"
    run_id = read_run_id(run)
    assert load_runs_index(tmp_path)[run_id]["last_cycle"] == 0
    assert read(cycle / "status.json")["status"] == "failed"
    assert not (run / "ROBIN_LITE_FULL_REPORT.md").exists()
    assert settings.model == "kimi"
    for path in (cycle / "cycle_failed.txt", run / "debug/robin.log"):
        assert "RuntimeError" in path.read_text()
        assert "sensitive user input" not in path.read_text()
    manifest = read(cycle / "manifest.json")
    assert manifest["settings"]["model"] == "kmodel_latest"
    assert manifest["settings"]["max_tokens"] == 2222
    assert "api_key" not in manifest["settings"]
    with pytest.raises(ValueError, match="model or configuration changed"):
        runner.run_next_cycle(run, [], settings_overrides={"model": "glm"})
    with pytest.raises(ValueError, match="Cannot mix"):
        runner.run_next_cycle(run, [], settings_overrides={"dry_run": False})
    with pytest.raises(ValueError, match="Retry"):
        runner.run_next_cycle(run, [str(source)])
    source.write_text("other")
    with pytest.raises(ValueError, match="Inputs"):
        runner.run_next_cycle(run, [])
    source.write_text("first")
    assert runner.run_next_cycle(run_id, [], output_base_dir=tmp_path) == run
    assert read(cycle / "status.json")["status"] == "completed"
    assert not (cycle / "cycle_failed.txt").exists()
    assert load_runs_index(tmp_path)[run_id]["last_cycle"] == 1
    assert not (cycle / "experimental_assay_summary_experimental.txt").exists()
    with pytest.raises(ValueError, match="new data"):
        runner.run_next_cycle(run, [])
    data = tmp_path / "new.csv"
    data.write_text("x,y\n1,2\n2,3\n")
    runner.run_next_cycle(run, [str(data)], settings_overrides={"model": "glm"})
    second = run / "cycle_2"
    assert read(second / "status.json") == {
        "status": "completed", "model": "gmodel", "cycle": 2, "dry_run": True,
    }
    assert read(cycle / "manifest.json") == manifest
    assert read(second / "manifest.json")["settings"]["max_tokens"] == 2222
    assert load_runs_index(tmp_path)[run_id]["last_cycle"] == 2
    assert (run / "ROBIN_LITE_FULL_REPORT.md").read_bytes() == (second / "ROBIN_LITE_FULL_REPORT.md").read_bytes()
    prompt = (second / "prompts_integrated_report.md").read_text()
    for kind in ("candidate", "assay"):
        ranking = second / "rankings" / f"{kind}_experimental_ranked.md"
        assert ranking.read_text().strip() in prompt


def test_snapshot_rollback_and_stale_round_removal(options, tmp_path, monkeypatch):
    config, settings = options
    data = tmp_path / "results.csv"
    data.write_text("x,y\n1,2\n2,3\n")
    config.data_file_paths = [str(data)]
    run = runner.run_robin_lite(config, settings)
    report = run / "ROBIN_LITE_FULL_REPORT.md"
    old_report = report.read_bytes()
    old_round = run / "experimental_assay_summary_experimental.txt"
    assert old_round.is_file()
    notes = run / "rankings" / "my-notes.md"
    notes.write_text("keep")
    data.write_text("x,y\n1,4\n2,6\n")

    def fail(*args, **kwargs):
        raise OSError("index unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(runner, "update_runs_index", fail)
        with pytest.raises(OSError):
            runner.run_next_cycle(run, [str(data)], config_overrides={"round_2_enabled": False})
    assert read(run / "cycle_2/status.json")["status"] == "failed"
    assert load_runs_index(tmp_path)[read_run_id(run)]["last_cycle"] == 1
    assert report.read_bytes() == old_report
    assert old_round.exists()
    assert "Cycle 1" in (run / "README.md").read_text()
    runner.run_next_cycle(run, [])
    assert not old_round.exists()
    assert (run / "cycle_1" / old_round.name).is_file()
    assert notes.read_text() == "keep"
    assert "cycle_2" in report.read_text()


@pytest.mark.parametrize("name", ["run_metrics.json", "RUN_PROVENANCE.json", "../stage.json"])
def test_checkpoint_must_not_overwrite_run_files(name, options):
    config, settings = options
    config.stage_checkpoint_filename = name
    with pytest.raises(ValueError, match="stage_checkpoint_filename"):
        runner.run_robin_lite(config, settings)


def test_reject_credential_file_as_evidence(options, tmp_path):
    config, settings = options
    secret = tmp_path / ".runtime" / "private.txt"
    secret.parent.mkdir()
    secret.write_text("private")
    config.evidence_file_paths = [str(secret)]
    with pytest.raises(ValueError, match="Credential"):
        runner.run_robin_lite(config, settings)
