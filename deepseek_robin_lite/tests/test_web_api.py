"""Exercise the local browser API without Qoder credentials or external services."""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from deepseek_robin_lite import llm, web_api
from deepseek_robin_lite.utils import make_run_dir, read_run_id, update_runs_index

_BASE = "http://127.0.0.1:7860"
_HEADERS = {"X-Robin": "1", "Origin": _BASE}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = web_api.create_app(tmp_path / ".agent", tmp_path)
    with TestClient(app, base_url=_BASE) as browser:
        yield browser


def _send(client, files=(), **updates):
    payload = {"mode": "chat", "model": "kimi", "dry_run": True, "text": "整理附件", **updates}
    parts = [("payload", (None, json.dumps(payload)))]
    parts.extend(("files", file) for file in files)
    return client.post("/api/send", files=parts, headers=_HEADERS)


def _finished(client, thread_id):
    deadline = time.monotonic() + 10
    while client.get("/api/state").json()["busy"]:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    response = client.get(f"/api/threads/{thread_id}")
    assert response.status_code == 200
    return response.json()


_PERSONAL = dict(base_url="https://gateway.example/v1", model="kimi", api_key="dummy-personal-key")


def _connect(client, **changes):
    return client.post("/api/connection", json={**_PERSONAL, **changes}, headers=_HEADERS)


@pytest.mark.parametrize("changes", [
    {"base_url": url} for url in (
        "http://remote.example", "http://localhost:8788/v1", "https://u:p@host",
        "https://gateway.example/v1?token=abc", "https://gateway.example/../other",
        "https://gateway.example/dummy-personal-key", "https://localhost:abc", "file:///tmp",
    )
] + [{"api_key": ""}, {"api_key": "not a key"}, {"model": "dummy-personal-key"}, {"model": "x\nabc"}])
def test_invalid_credentials_never_reach_a_provider(client, monkeypatch, changes):
    monkeypatch.setattr(llm, "test_connection", lambda *a: pytest.fail("Invalid credentials sent"))
    result = _connect(client, **changes)
    assert result.status_code == 400
    assert _PERSONAL["api_key"] not in result.text
    assert client.get("/api/connection").json() == {}


def test_probe_does_not_leak_or_replace_a_working_key_on_failure(client, monkeypatch, tmp_path):
    def probe(connection):
        if connection.api_key != _PERSONAL["api_key"]:
            raise llm._CallFailed(f"HTTP 401: {connection.api_key}")

    monkeypatch.setattr(llm, "test_connection", probe)
    url = "http://127.0.0.1:8888/v1"
    saved = _connect(client, kind="workbuddy", base_url=url + "/chat/completions").json()
    assert saved == {"base_url": url, "model": "kimi", "kind": "workbuddy", "endpoint_id": saved["endpoint_id"]}
    assert client.post("/api/connection", json=_PERSONAL).status_code == 403
    assert _connect(client, extra="unknown").status_code == 422
    failed = _connect(client, api_key="another-dummy")
    assert failed.status_code == 502 and "401" in failed.text and "another-dummy" not in failed.text
    assert client.get("/api/connection").json() == saved
    with TestClient(web_api.create_app(tmp_path / ".agent", tmp_path), base_url=_BASE) as fresh:
        assert fresh.get("/api/connection").json() == {}
    monkeypatch.setattr(llm, "test_connection", lambda _: client.delete("/api/connection", headers=_HEADERS))
    assert _connect(client).status_code == 409
    assert client.get("/api/connection").json() == {}


def test_cli_probe_and_chat_do_not_use_api_credentials(client, monkeypatch):
    calls = []

    def complete(model, system, prompt, *, timeout, cancelled=None):
        calls.append((model, prompt))
        if model == "unavailable":
            raise web_api.codebuddy.CodeBuddyError("请登录 WorkBuddy Code。")
        return ("OK" if cancelled is None else "CLI reply", {})

    monkeypatch.setattr(web_api.codebuddy, "complete", complete)
    monkeypatch.setattr(llm, "_make_client", lambda *a: pytest.fail("Unexpected HTTP client"))
    cli = {"kind": "workbuddy_cli"}
    rejected = _connect(client, **cli)
    assert rejected.status_code == 422 and _PERSONAL["api_key"] not in rejected.text
    assert client.post("/api/connection", headers=_HEADERS, json={**cli, "model": "--help"}).status_code == 400
    assert calls == []
    saved = client.post("/api/connection", headers=_HEADERS, json=cli).json()
    assert saved == {**cli, "model": "default", "base_url": "", "endpoint_id": saved["endpoint_id"]}
    assert calls == [("default", "Reply OK.")]
    failure = client.post("/api/connection", headers=_HEADERS, json={**cli, "model": "unavailable"})
    assert failure.status_code == 502 and "请登录" in failure.text
    assert client.get("/api/connection").json() == saved
    args = dict(model="default", endpoint_id=saved["endpoint_id"], dry_run=False)
    tid = _send(client, **args).json()["id"]
    record = _finished(client, tid)
    assert record["messages"][-1]["content"] == "CLI reply"
    assert len(calls) == 3 and json.loads(calls[-1][1])["question"] == "整理附件"
    assert client.delete("/api/connection", headers=_HEADERS).is_success
    assert _send(client, id=tid, **args).status_code == 409


def test_no_standalone_account_or_callback(client):
    assert "注册应用" not in client.get("/").text
    for path in ("workbuddy", "workbuddy/callback"):
        assert client.get("/api/" + path).status_code == 404
    assert client.post("/api/workbuddy/login", headers=_HEADERS, json={}).status_code == 404
    assert client.get("/api/workbuddy/callback", headers={
        "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "cross-site",
    }).status_code == 403


def test_thread_binds_endpoint_even_with_qoder_alias(client, monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "test_connection", lambda _: None)
    monkeypatch.setattr("socket.socket.connect", lambda *a: pytest.fail("Unexpected network access"))
    endpoint = _connect(client).json()["endpoint_id"]
    local = _send(client).json()["id"]
    assert not _finished(client, local)["endpoint_id"]
    assert _send(client, id=local, endpoint_id=endpoint).status_code == 400
    assert _send(client, model="glm", endpoint_id=endpoint).status_code == 409
    tid = _send(client, mode="research", endpoint_id=endpoint, options={
        "literature_query_count": 1, "candidate_count": 2, "assay_count": 2,
        "ranking_pair_count": 1, "falcon_subqueries": 0,
    }).json()["id"]
    record = _finished(client, tid)
    assert record["status"] == "completed" and record["research_endpoint_id"] == endpoint
    assert client.delete(f"/api/threads/{tid}", headers=_HEADERS).is_success
    rid = client.get("/api/state").json()["runs"][0]["id"]
    tid = client.post("/api/import", json={"id": rid}, headers=_HEADERS).json()["id"]
    assert _finished(client, tid)["endpoint_id"] == endpoint
    assert _send(client, id=tid).status_code == 400
    assert client.delete("/api/connection", headers=_HEADERS).is_success
    assert _send(client, id=tid, endpoint_id=endpoint).status_code == 409
    other = _connect(client, base_url="https://other.example/v1").json()["endpoint_id"]
    assert _send(client, id=tid, endpoint_id=other).status_code == 400
    assert _send(client, id=tid, endpoint_id=endpoint).status_code == 409
    assert _connect(client, api_key="replacement-key").json()["endpoint_id"] == endpoint
    assert _send(client, id=tid, endpoint_id=endpoint).is_success
    assert _finished(client, tid)["status"] == "completed"
    for path in tmp_path.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert all(value not in content for value in (b"gateway.example", b"dummy-personal-key", b"replacement-key"))


def test_chat_lifecycle_and_ordered_attachments(client, tmp_path):
    state = client.get("/api/state").json()
    assert state == dict(busy=False, runs=[], threads=[], models=list(web_api.MODELS),
                         output_base_dir=str(tmp_path.resolve()))
    sent = _send(client, [("说明.md", b"notes"), ("values.csv", b"d,v")], kinds=["evidence", "data"])
    assert sent.status_code == 200
    tid = sent.json()["id"]
    record = _finished(client, tid)
    assert record["status"] == "completed" and record["progress"] is None and not record["files"]
    assert record["messages"][0]["attachments"] == [
        {"name": "说明.md", "kind": "evidence"}, {"name": "values.csv", "kind": "data"}
    ]
    assert next((tmp_path / ".agent/uploads").glob("*/说明.md")).read_bytes() == b"notes"
    assert _send(client, id=tid, text="继续", model="glm").json() == {"id": tid}
    assert len(_finished(client, tid)["messages"]) == 4
    thread = f"/api/threads/{tid}"
    assert client.post(thread + "/stop", json={"turn": "stale"}, headers=_HEADERS).status_code == 409
    assert client.post(thread + "/rename", json={"title": "重新命名"}, headers=_HEADERS).is_success
    summary = client.get("/api/state").json()["threads"][0]
    assert summary["title"] == "重新命名" and "messages" not in summary
    assert client.delete(thread, headers=_HEADERS).is_success
    assert client.get(thread).status_code == 404


def test_research_progress_and_artifacts_offline(client, monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("Offline research must not access the network")

    monkeypatch.setattr("socket.socket.connect", no_network)
    sent = _send(client, mode="research", options={
        "literature_query_count": 1, "candidate_count": 2, "assay_count": 2,
        "ranking_pair_count": 1, "falcon_subqueries": 0,
    })
    tid = sent.json()["id"]
    record = _finished(client, tid)
    assert record["status"] == "completed" and record["research_dry_run"]
    progress = record["progress"]
    assert progress["done"] == progress["total"] == len(progress["stages"]) == 14
    assert progress["calls"] == progress["tokens"] == 0
    assert {"ROBIN_LITE_FULL_REPORT.md", "experimental_recommendations.md", "source_tier_audit.csv",
            "ranked_therapeutic_candidates.csv", "cycle_1_summary.md"} <= {f["name"] for f in record["files"]}
    assert _send(client, id=tid, mode="research").status_code == 400
    assert _send(client, id=tid, mode="retry").status_code == 400
    assert client.delete(f"/api/threads/{tid}", headers=_HEADERS).is_success
    rid = client.get("/api/state").json()["runs"][0]["id"]
    restored = client.post("/api/import", json={"id": rid}, headers=_HEADERS).json()
    assert _finished(client, restored["id"])["files"] == record["files"]


def test_static_routes_and_browser_boundary(client, tmp_path, monkeypatch):
    monkeypatch.setattr(web_api, "_WEB", tmp_path.resolve())
    (tmp_path / "index.html").write_text("Robin")
    (tmp_path / "private.txt").write_text("private")
    assert client.get("/").text == "Robin"
    assert client.get("/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}).text == "Robin"
    assert client.get("/static/private.txt").status_code == 404
    assert client.get("/static/%2e%2e/private.txt").status_code == 404
    assert client.get("/docs").status_code == 404
    for headers in ({"Host": "localhost.evil"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
        assert client.get("/api/state", headers=headers).status_code == 403
    for headers in ({}, {**_HEADERS, "Origin": "http://127.0.0.1:8888"}):
        assert client.post("/api/send", headers=headers).status_code == 403
    response = client.post("/api/send", headers={**_HEADERS, "Content-Length": "99999999"})
    assert response.status_code == 413


@pytest.mark.parametrize("changes", [
    {"model": "dmodel"}, {"mode": "cli"}, {"dry_run": "false"}, {"options": {"max_tokens": 0}},
    {"options": {"max_concurrent_requests": 5}}, {"options": {"output_label": "../private"}},
    {"options": {"base_url": "https://example.org"}}, {"options": {"output_base_dir": "/tmp"}},
    {"options": {"data_file_paths": ["/private.txt"]}}, {"api_key": "synthetic-secret"},
    {"text": " "}, {"kinds": ["evidence"]},
])
def test_reject_unsupported_or_sensitive_parameters(client, changes):
    response = _send(client, **changes)
    assert response.status_code in {400, 422}
    assert isinstance(response.json()["detail"], str) and "synthetic-secret" not in response.text
    assert not client.get("/api/state").json()["threads"]


@pytest.mark.parametrize(("name", "kind"), [
    ("../file.md", "evidence"), ("dir\\file.md", "evidence"), (".env.txt", "evidence"),
    ("MODEL-KEYS.json", "evidence"), ("QODER_MODELS_API_KEYS_FOR_CODEX.txt", "evidence"),
    ("notes.txt", "data"), ("file.fcs", "evidence"), ("file.fcs", "data"),
])
def test_reject_invalid_attachments(client, tmp_path, name, kind):
    assert _send(client, [(name, b"content")], kinds=[kind]).status_code == 400
    assert not (tmp_path / ".agent/uploads").exists()


def test_upload_total_and_cleanup_on_error(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_api, "_MAX_UPLOAD", 5)
    response = _send(client, [("a.md", b"abc"), ("b.md", b"def")], kinds=["evidence", "evidence"])
    assert response.status_code == 413
    assert _send(client, [("a.md", b"ab")], kinds=["evidence"], id="unknown").status_code == 404
    assert not list((tmp_path / ".agent/uploads").glob("*"))


def test_attachment_count_and_multipart_shape(client):
    files = [(f"{i}.md", b"abc") for i in range(13)]
    assert _send(client, files, kinds=["evidence"] * len(files)).status_code == 400
    assert _send(client, [("a.md", b"x"), ("A.md", b"y")], kinds=["evidence", "evidence"]).status_code == 400
    assert client.post("/api/send", json={"payload": "{}"}, headers=_HEADERS).status_code == 415
    assert not client.get("/api/state").json()["threads"]


def _history(base: Path):
    path = make_run_dir("demo", base)
    rid = read_run_id(path)
    update_runs_index(base, rid, question_goal="Test", last_cycle=1)
    for n, status in [(1, "completed"), (2, "failed")]:
        cycle = path / f"cycle_{n}"
        cycle.mkdir()
        settings = {"dry_run": True, "model": "dmodel"}
        manifest = {"config": {"question_goal": "Test"}, "cycle": n, "settings": settings}
        (cycle / "manifest.json").write_text(json.dumps(manifest))
        (cycle / "status.json").write_text(json.dumps(dict(cycle=n, status=status, **settings)))
        (cycle / "ROBIN_LITE_FULL_REPORT.md").write_text(f"cycle {n}")
    (path / "stage_done.json").write_text('{"cycle_1.summary":"x", "cycle_2.data_analysis":"x"}')
    (path / "run_metrics.json").write_text('{"calls": 4, "total_tokens": 100}')
    return rid, path


def test_import_failed_run_exposes_only_completed_artifacts(client, tmp_path):
    rid, path = _history(tmp_path)
    runs = client.get("/api/state").json()["runs"]
    assert runs == [{"id": rid, "title": "Test", "cycle": 2}]
    response = client.post("/api/import", json={"id": rid}, headers=_HEADERS)
    tid = response.json()["id"]
    thread = f"/api/threads/{tid}"
    record = client.get(thread).json()
    assert record["status"] == "failed"
    assert record["read_only"] is True
    assert _send(client, id=tid, mode="retry", model="deepseek").status_code == 400
    progress = record["progress"]
    assert progress["cycle"] == 2 and progress["done"] == 1 and progress["stage"] == "对照历轮结果"
    assert progress["tokens"] == 100 and progress["calls"] == 4
    assert len(record["files"]) == 1 and record["files"][0]["cycle"] == 1
    route = thread + "/files/" + record["files"][0]["key"]
    assert client.get(route).text == "cycle 1"
    assert client.get(thread + "/files/manifest.json").status_code == 404
    report = path / "cycle_1/ROBIN_LITE_FULL_REPORT.md"
    data = b"x" * (web_api._PREVIEW + 10)
    report.write_bytes(data)
    response = client.get(route)
    assert response.headers["x-robin-truncated"] == "1"
    assert response.headers["content-type"].startswith("text/plain")
    assert response.content == data[:web_api._PREVIEW]
    download = client.get(route + "?download=1")
    assert download.content == data and download.headers["content-disposition"].startswith("attachment")
    report.unlink()
    report.symlink_to(path / "cycle_2/ROBIN_LITE_FULL_REPORT.md")
    assert client.get(route).status_code == 404
    assert client.delete(thread, headers=_HEADERS).is_success
    assert path.exists()


def test_only_import_known_runs_in_output_directory(client, tmp_path):
    rid, path = _history(tmp_path)
    assert client.post("/api/import", headers=_HEADERS, json={"id": str(path)}).status_code == 422
    (path / "RUN_ID").write_text("other")
    assert client.post("/api/import", headers=_HEADERS, json={"id": rid}).status_code == 404
    outside = tmp_path / "nested" / "other"
    outside.mkdir(parents=True)
    (outside / "RUN_ID").write_text(rid)
    update_runs_index(tmp_path, rid, run_dir=outside)
    assert client.get("/api/state").json()["runs"] == []
    assert client.post("/api/import", headers=_HEADERS, json={"id": rid}).status_code == 404


def test_health_exposes_only_availability_flags(client, monkeypatch):
    def health(url, *, trust_env, timeout):
        assert url == "http://127.0.0.1:8788/health" and not trust_env and timeout == 1
        return httpx.Response(200, text="private")

    monkeypatch.setattr(web_api.httpx, "get", health)
    monkeypatch.setattr(web_api.codebuddy, "available", lambda: False)
    assert client.get("/api/health").json() == {"online": True, "codebuddy": False}

    def timeout(*args, **kwargs):
        raise httpx.TimeoutException("private")

    monkeypatch.setattr(web_api.httpx, "get", timeout)
    monkeypatch.setattr(web_api.codebuddy, "available", lambda: True)
    assert client.get("/api/health").json() == {"online": False, "codebuddy": True}
