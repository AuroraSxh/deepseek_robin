"""Exercise the CLI and the Gradio callbacks without credentials or network access."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from filelock import FileLock, Timeout

from deepseek_robin_lite import cli
from deepseek_robin_lite.qoder import BASE_URL, MODELS


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GRADIO_ANALYTICS_ENABLED", "False")


@pytest.fixture
def ui(monkeypatch):
    from deepseek_robin_lite import ui

    monkeypatch.setattr(ui, "_run_state", ui._run_state.copy())
    return ui


@pytest.mark.parametrize("model", [None, *MODELS, *MODELS.values()])
def test_run_only_uses_qoder_models(monkeypatch, tmp_path, model):
    monkeypatch.setenv("DEEPSEEK_MODEL", "unrelated-model")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://example.org/v1")
    captured = []

    def run(config, settings):
        captured.append((config, settings))
        return tmp_path

    monkeypatch.setattr(cli, "run_robin_lite", run)
    args = ["run", "--goal", "sample", "--dry-run", "--no-resume"]
    assert cli.main([*args, "--model", model] if model else args) == 0
    config, settings = captured[0]
    expected_model = MODELS.get(model or "deepseek", model)
    assert (settings.model, settings.base_url) == (expected_model, BASE_URL)
    assert not config.resume_existing and not settings.cache_enabled
    assert settings.dry_run


def test_cli_rejects_unlisted_model_and_excess_concurrency():
    for option, argument in (("--model", "unlisted"), ("--max-concurrent", "5")):
        with pytest.raises(SystemExit) as error:
            cli.build_parser().parse_args(["run", "--goal", "demo", option, argument])
        assert error.value.code == 2


def test_cycle_keeps_implicit_settings_and_accepts_evidence(monkeypatch, tmp_path):
    calls = []

    def cycle(run_id, data_paths, **kwargs):
        calls.append((run_id, data_paths, kwargs))
        return tmp_path

    monkeypatch.setattr(cli, "run_next_cycle", cycle)
    args = ["cycle", "--continue-from", "sample-ABCDEF", "--dry-run"]
    assert cli.main(args) == 0
    run_id, data, kwargs = calls.pop()
    assert run_id == "sample-ABCDEF" and not data
    assert kwargs["settings_overrides"] == {"dry_run": True}
    assert not kwargs["config_overrides"]

    source = tmp_path / "evidence.md"
    source.write_text("example", encoding="utf-8")
    assert cli.main([*args, "--evidence-file", source.name, "--max-tokens", "3000", "--model", "kimi"]) == 0
    _, _, kwargs = calls.pop()
    assert kwargs["config_overrides"] == {"evidence_file_paths": [str(source)]}
    assert kwargs["settings_overrides"] == {"dry_run": True, "max_tokens": 3000, "model": MODELS["kimi"]}


def test_evidence_dir_ignores_hidden_files_and_external_links(tmp_path):
    folder = tmp_path / "sources"
    folder.mkdir()
    source = folder / "source.md"
    source.touch()
    (folder / ".cache").mkdir()
    (folder / ".cache" / "prompt.json").touch()
    (folder / "model-keys.json").touch()
    (folder / "QODER_MODELS_API_KEYS_FOR_CODEX.txt").touch()
    private = folder / ".runtime"
    private.mkdir()
    (private / "config.json").touch()
    extra = tmp_path / "outside.md"
    extra.touch()
    try:
        (folder / "link.md").symlink_to(extra)
    except OSError:
        pass  # Symlinks require elevated privileges on some Windows hosts.
    assert cli._collect_evidence_paths(str(folder), [str(source)]) == [str(source)]
    with pytest.raises(ValueError, match="--evidence-dir"):
        cli._collect_evidence_paths(str(private), [])
    with pytest.raises(ValueError, match="--evidence-file"):
        cli._collect_evidence_paths(None, ["missing.md"])


def test_cli_failed_cycle_nonzero_and_redacted(monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise RuntimeError("failed Bearer synthetic-token")

    monkeypatch.setattr(cli, "run_next_cycle", fail)
    assert cli.main(["cycle", "--continue-from", "sample-ABCDEF", "--dry-run"]) == 1
    streams = capsys.readouterr()
    assert "OK:" not in streams.out
    assert "RuntimeError" in streams.err and "synthetic-token" not in streams.err


@pytest.mark.parametrize("args, directory, host, port", [
    ([], "robin_output", "127.0.0.1", 7860),
    (["--host", "::1", "--port", "8070", "--output-base-dir", "my runs"], "my runs", "::1", 8070),
])
def test_ui_default_starts_one_local_agent(ui, monkeypatch, tmp_path, args, directory, host, port):
    import uvicorn

    output = tmp_path.resolve() / directory
    state = output / ".agent"
    service_lock = FileLock(state / "server.lock", timeout=0)
    app = object()
    started = []

    def create_app(state_dir, output_dir):
        assert (state_dir, output_dir) == (state, output)
        assert state_dir.is_dir()
        with pytest.raises(Timeout):
            service_lock.acquire()
        return app

    def run(actual, **options):
        assert actual is app
        assert (options["host"], options["port"]) == (host, port)
        assert options["workers"] == 1
        assert options["access_log"] is False and options["proxy_headers"] is False
        with pytest.raises(Timeout):
            service_lock.acquire()
        started.append(actual)

    monkeypatch.setitem(sys.modules, "deepseek_robin_lite.web_api", SimpleNamespace(create_app=create_app))
    monkeypatch.setattr(uvicorn, "run", run)
    assert ui.main(args) == 0
    assert started == [app]
    with service_lock:
        with pytest.raises(SystemExit) as error:
            ui.main(args)
        assert error.value.code == 2
    assert started == [app]


def test_ui_classic_remains_available(ui, monkeypatch):
    calls = []
    monkeypatch.setattr(ui, "launch_app", lambda *args, **kwargs: calls.append((args, kwargs)))
    assert ui.main(["--classic", "--host", "localhost", "--port", "8050", "--output-base-dir", "runs"]) == 0
    assert calls == [(("localhost", 8050), {"output_base_dir": "runs"})]
    assert not Path("runs/.agent").exists()


@pytest.mark.parametrize("args", [
    ["--host", "0.0.0.0"], ["--share"], ["--port", "0"], ["--classic", "--port", "65536"],
])
def test_ui_rejects_remote_host_sharing_and_invalid_ports(ui, args):
    with pytest.raises(SystemExit) as error:
        ui.main(args)
    assert error.value.code == 2


@pytest.mark.parametrize("name", [".agent", ".agent/server.lock"])
def test_ui_rejects_symlinks_to_agent_state(ui, monkeypatch, tmp_path, name):
    def unexpected(*args):
        pytest.fail("must not open linked agent state")

    monkeypatch.setitem(sys.modules, "deepseek_robin_lite.web_api", SimpleNamespace(create_app=unexpected))
    link = tmp_path / "robin_output" / name
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(tmp_path / "outside", target_is_directory=name == ".agent")
    except OSError:
        pytest.skip("Symlinks not supported on this host")
    with pytest.raises(SystemExit) as error:
        ui.main([])
    assert error.value.code == 2
    assert not (tmp_path / "outside").exists()


def test_ui_only_offers_qoder_models_and_blocks_public_access(ui, monkeypatch):
    pytest.importorskip("gradio")
    # Gradio 6 creates an unclosed fallback loop per lock outside a running loop.
    async def build_components():
        return ui.build_app().get_config_file()["components"]

    components = asyncio.run(build_components())
    model = next(c["props"] for c in components if c["type"] == "dropdown")
    assert {alias for _, alias in model["choices"]} == {"deepseek", "glm", "kimi", "minimax"}
    assert model["value"] == "deepseek"
    assert not any(c["props"].get("type") == "password" for c in components)
    monkeypatch.setattr(ui, "build_app", lambda: pytest.fail("should not build a public UI"))
    with pytest.raises(ValueError):
        ui.launch_app(share=True)
    with pytest.raises(ValueError):
        ui.launch_app(server_name="0.0.0.0")


def test_ui_startup_failure_visible_and_does_not_reuse_old_run(ui, tmp_path):
    def fail():
        raise ValueError("invalid Bearer synthetic-token")

    ui._run_state.update(run_dir=tmp_path)
    ui._launch_background(fail)
    ui._run_state["thread"].join(5)
    progress, metrics, paths = ui._format_progress()
    assert "ValueError" in progress and "synthetic-token" not in progress
    assert not metrics and not paths
    assert not ui._run_state["running"]


def test_ui_uses_assigned_directory_and_selected_model(ui, monkeypatch, tmp_path):
    directory = tmp_path / "assigned"
    directory.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    captured = []

    def run(config, settings, *, on_run_dir):
        on_run_dir(directory)
        captured.append((config, settings, ui._format_progress()))
        return directory

    monkeypatch.setattr(ui, "run_robin_lite", run)
    ui._start_pipeline(
        "goal", "", "", ["evidence.md"], [], "", str(tmp_path), "sample",
        5, 8, 5, 20, 5, 4, True, True, True, "minimax", 6500, 2, True,
    )
    ui._run_state["thread"].join(5)
    config, settings, (_, _, paths) = captured[0]
    assert config.evidence_file_paths == ["evidence.md"]
    assert settings.model == MODELS["minimax"] and settings.dry_run
    assert str(directory) in paths and str(other) not in paths


def test_ui_cycle_inherits_limits_and_rejects_duplicate_start(ui, monkeypatch, tmp_path):
    started = threading.Event()
    finish = threading.Event()
    calls = []

    def run_next(previous, data_paths, **kwargs):
        calls.append((previous, data_paths, kwargs))
        started.set()
        finish.wait(5)
        return tmp_path

    monkeypatch.setattr(ui, "run_next_cycle", run_next)
    args = (str(tmp_path), [], str(tmp_path), "glm", 6500, 2, True)
    ui._start_next_cycle(*args)
    try:
        assert started.wait(5)
        assert "已有任务" in ui._start_next_cycle(*args)
    finally:
        finish.set()
        ui._run_state["thread"].join(5)
    assert len(calls) == 1
    previous, data, kwargs = calls[0]
    assert previous == tmp_path and not data
    settings = kwargs["settings_overrides"]
    assert "max_tokens" not in settings and "max_concurrent_requests" not in settings
    assert settings == {"dry_run": True, "model": MODELS["glm"]}
    assert ui._input_paths(["a", Path("b"), SimpleNamespace(name="c")]) == ["a", "b", "c"]


@pytest.mark.parametrize("status", ["failed", "completed"])
def test_ui_progress_uses_current_cycle_status(ui, tmp_path, status):
    cycle = tmp_path / "cycle_1"
    cycle.mkdir()
    (tmp_path / "cycle_notes").mkdir()
    (cycle / "status.json").write_text(json.dumps({"status": status, "dry_run": True}), encoding="utf-8")
    stages = {
        f"cycle_1.{s}": "done" for s in ui.PER_CYCLE_STAGES
        if not s.startswith("round_2.") and s != "cross_cycle_reflection"
    }
    stages["integrated_report"] = "done"
    (tmp_path / "stage_done.json").write_text(json.dumps(stages), encoding="utf-8")
    ui._run_state.update(run_dir=tmp_path)
    progress, _, paths = ui._format_progress()
    assert "Dry-run" in progress
    assert "cycle_1/status.json" in paths and "README.md" in paths
    if status == "failed":
        assert "未完成" in progress and "整合报告已生成" not in progress
        assert "ROBIN_LITE_FULL_REPORT.md" not in paths
    else:
        assert "100%" in progress and "整合报告已生成" in progress
        assert "ranked_therapeutic_candidates.csv" in paths


@pytest.mark.parametrize("inputs, expected", [([], "1/13"), (["sample.csv"], "1/19")])
def test_ui_round_two_progress_depends_on_current_inputs(ui, tmp_path, inputs, expected):
    cycle = tmp_path / "cycle_1"
    cycle.mkdir()
    status = {"status": "running", "model": MODELS["kimi"]}
    config = {"round_2_enabled": True, "closed_loop_update": True, "data_file_paths": inputs}
    (cycle / "status.json").write_text(json.dumps(status), encoding="utf-8")
    (cycle / "manifest.json").write_text(json.dumps({"config": config}), encoding="utf-8")
    (tmp_path / "stage_done.json").write_text('{"cycle_1.data_analysis": true}', encoding="utf-8")
    ui._run_state.update(run_dir=tmp_path, running=True)
    progress, _, _ = ui._format_progress()
    assert expected in progress and MODELS["kimi"] in progress
