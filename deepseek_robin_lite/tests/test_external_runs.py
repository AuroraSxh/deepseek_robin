"""Exercise provider binding and recovery without credentials or network requests."""

import json

import pytest

from deepseek_robin_lite import conversations, runner
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.connections import ApiConnection, CodeBuddyConnection


def connection(host="research.example.org", model="lab/model-v1", key="dummy-personal-key"):
    return ApiConnection(base_url=f"https://{host}/v1", model=model, api_key=key)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def project(tmp_path, monkeypatch):
    clients = []
    monkeypatch.setattr(runner, "make_client", clients.append)
    monkeypatch.setattr(runner, "_run_one_cycle", lambda **kw: None)
    monkeypatch.setattr(runner, "_write_global_integrated_report", lambda *args: None)
    config = RobinLiteConfiguration(question_goal="Compare reviews", output_base_dir=tmp_path)
    data = tmp_path / "new.csv"
    data.write_text("a,b\n1,2\n", encoding="utf-8")
    return config, clients, [str(data)]


def test_personal_connection_retry_and_rotation(project, monkeypatch):
    config, clients, data = project
    original = connection()
    settings = DeepSeekSettings(connection=original, max_tokens=2500, max_concurrent_requests=1)
    paths = []

    def fail(**kw):
        raise RuntimeError(f"{original.api_key} {original.base_url}")

    with monkeypatch.context() as patch:
        patch.setattr(runner, "_run_one_cycle", fail)
        with pytest.raises(RuntimeError):
            runner.run_robin_lite(config, settings, on_run_dir=paths.append)
    run, = paths
    cycle = run / "cycle_1"
    assert read(cycle / "status.json")["status"] == "failed"
    failure = (cycle / "cycle_failed.txt").read_text(encoding="utf-8")
    assert original.api_key not in failure and original.base_url not in failure
    manifest = read(cycle / "manifest.json")
    for item in (manifest, read(run / "run_provenance.json")):
        assert item["provider"] == "external"
        assert item["endpoint_id"] == original.fingerprint
        assert item["effort"] is None
    assert manifest["settings"]["model"] == original.model
    for other in (None, connection(host="other.example.org"), connection(model="other")):
        with pytest.raises(ValueError, match="接入"):
            runner.run_next_cycle(run, [], connection=other)
    with pytest.raises(ValueError, match="原模型"):
        runner.run_next_cycle(run, [], connection=original, settings_overrides={"model": "other"})
    assert len(clients) == 1
    renewed = connection(key="rotated-personal-key")
    runner.run_next_cycle(run, [], connection=renewed,
                          settings_overrides={"model": renewed.model, "dry_run": False})
    assert clients[-1].connection.api_key == renewed.api_key
    assert clients[-1].max_tokens == 2500 and clients[-1].max_concurrent_requests == 1
    assert read(cycle / "manifest.json") == manifest
    assert read(cycle / "status.json")["status"] == "completed"
    runner.run_next_cycle(run, data, settings=DeepSeekSettings(connection=renewed))
    assert read(run / "cycle_2/manifest.json")["endpoint_id"] == original.fingerprint
    for path in run.rglob("*"):
        if path.is_file():
            contents = path.read_bytes()
            for private in (original.api_key, renewed.api_key, original.base_url, "api_key"):
                assert private.encode() not in contents
    for name in ("README.md", "run_metrics_summary.md"):
        assert "Qoder" not in (run / name).read_text(encoding="utf-8")


def test_cli_run_can_only_continue_on_same_cli_model(project):
    config, clients, data = project
    cli = CodeBuddyConnection("kimi")
    run = runner.run_robin_lite(config, DeepSeekSettings(connection=cli))
    assert conversations._research_state(run)["research_endpoint_id"] == cli.fingerprint
    for wrong in (None, CodeBuddyConnection(), connection(model="kimi")):
        with pytest.raises(ValueError, match="接入"):
            runner.run_next_cycle(run, data, connection=wrong)
    assert len(clients) == 1
    runner.run_next_cycle(run, data, connection=cli)
    assert read(run / "cycle_2/manifest.json")["provider"] == "workbuddy_cli"
    assert "WorkBuddy 本机 CLI" in (run / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("service", [None, connection()])
def test_resume_231_checkpoint_with_matching_service(project, service):
    config, clients, _ = project
    run = runner.run_robin_lite(config, DeepSeekSettings(connection=service))
    cycle = run / "cycle_1"
    for file, changes in (("manifest.json", {"version": "2.3.1"}), ("status.json", {"status": "failed"})):
        path = cycle / file
        path.write_text(json.dumps({**read(path), **changes}), encoding="utf-8")
    runner.run_next_cycle(run, [], connection=service)
    assert clients[-1].connection == service
    assert read(cycle / "status.json")["status"] == "completed"


def test_cannot_reroute_existing_run_even_with_qoder_model_name(project):
    config, clients, data = project
    api = connection(model="dmodel")
    external = DeepSeekSettings(connection=api)
    run = runner.run_robin_lite(config, external)
    for settings in (None, DeepSeekSettings(), DeepSeekSettings(connection=connection(model="other"))):
        with pytest.raises(ValueError, match="接入"):
            runner.run_next_cycle(run, data, settings=settings)
    assert len(clients) == 1
    path = run / "cycle_1/manifest.json"
    edited = read(path)
    edited["provider"] = "qoder"
    edited.pop("endpoint_id")
    path.write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(ValueError, match="接入"):
        runner.run_next_cycle(run, data)
    assert not (run / "cycle_2").exists()
    local_run = runner.run_robin_lite(config)
    with pytest.raises(ValueError, match="接入"):
        runner.run_next_cycle(local_run, data, settings=external)
    assert len(clients) == 2


@pytest.mark.parametrize("model, model_id, effort", [
    ("kimi", "kmodel_latest", "max"),
    ("minimax", "mmodel", None),
])
def test_previous_qoder_patch_can_recover_but_not_older_versions(project, model, model_id, effort):
    config, clients, _ = project
    run = runner.run_robin_lite(config, DeepSeekSettings(model=model, dry_run=True))
    path = run / "cycle_1/manifest.json"
    status = run / "cycle_1/status.json"
    status.write_text(json.dumps({**read(status), "status": "failed"}), encoding="utf-8")
    path.write_text(json.dumps({**read(path), "version": "2.2.0"}), encoding="utf-8")
    with pytest.raises(ValueError, match="version"):
        runner.run_next_cycle(run, [])
    path.write_text(json.dumps({**read(path), "version": "2.3.0", "effort": "max"}), encoding="utf-8")
    runner.run_next_cycle(run, [])
    assert clients[-1].connection is None and clients[-1].model == model_id
    assert read(path)["effort"] == effort
    assert read(run / "run_provenance.json")["effort"] == effort
    assert f"思考档位：{effort or '未指定'}" in (run / "README.md").read_text(encoding="utf-8")
    assert read(status)["status"] == "completed"
