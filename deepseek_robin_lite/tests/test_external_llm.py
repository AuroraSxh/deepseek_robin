"""Exercise compatible APIs through the real SDK, with transport replaced locally."""

import json
from dataclasses import replace

import httpx
import pytest

from deepseek_robin_lite import debug_log, llm, qoder
from deepseek_robin_lite.configuration import DeepSeekSettings
from deepseek_robin_lite.connections import ApiConnection, CodeBuddyConnection


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_PROJECT_ID", "OPENAI_ORG_ID"):
        monkeypatch.setenv(name, "do-not-use")
    monkeypatch.setattr(qoder, "read_model_key", lambda _: pytest.fail("unexpected Qoder access"))
    monkeypatch.setattr(debug_log, "_log_path", tmp_path / "debug.log")
    llm.reset_metrics()
    yield DeepSeekSettings(
        connection=ApiConnection(
            base_url="https://api.example.org/v1", model="vendor/model-A", api_key="sk-test-only-1234",
        ),
        cache_dir=tmp_path / "cache",
    )
    llm.reset_metrics()


@pytest.fixture
def transport(monkeypatch):
    requests = []

    def install(response):
        def handle(self, request):
            requests.append(request)
            return response

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
        return requests

    return install


def _json(text="answer", finish="stop"):
    return httpx.Response(200, json={
        "model": "vendor/model-A-snapshot",
        "choices": [{"message": {"content": text}, "finish_reason": finish}],
        "usage": {"total_tokens": 10},
    })


def _stream(*parts):
    def frame(part):
        return {"model": "vendor/model-A-snapshot", "choices": [
            {"delta": {"content": part}, "finish_reason": None if part else "stop"}
        ]}

    frames = "".join(f"data: {json.dumps(frame(part))}\n\n" for part in (*parts, None))
    return httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, text=frames + "data: [DONE]\n\n",
    )


@pytest.mark.parametrize("streaming", [False, True])
def test_request_and_json_response(settings, transport, streaming):
    requests = transport(_json())
    chunks = []
    with llm.make_client(settings) as client:
        assert not client._client.trust_env and not client._client.follow_redirects
        assert client.max_retries == 0
        answer = llm.call_deepseek(client, settings, "question", on_delta=chunks.append if streaming else None)
    assert answer == "answer"
    assert chunks == (["answer"] if streaming else [])
    assert llm.get_metrics_snapshot()["total_tokens"] == 10
    request, = requests
    assert request.url == "https://api.example.org/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer " + settings.connection.api_key
    assert "do-not-use" not in request.headers.values()
    assert json.loads(request.content) == {
        "model": "vendor/model-A", "max_tokens": settings.max_tokens, "stream": streaming,
        "messages": [{"role": "system", "content": llm.SYSTEM_PROMPT}, {"role": "user", "content": "question"}],
    }


def test_sse_with_model_alias_and_ordinary_text_resembling_key(settings, transport):
    requests = transport(_stream("first", " sk-t", "ype", "s"))
    chunks = []
    with llm.make_client(settings) as client:
        answer = llm.call_deepseek(client, settings, "question", on_delta=chunks.append)
    assert chunks[0] == "first"
    assert "".join(chunks) == answer == "first sk-types"
    request, = requests
    assert "stream_options" not in json.loads(request.content)


@pytest.mark.parametrize("kind", ["error", "sse", "json", "chat_json"])
def test_never_publish_or_cache_echoed_secret(settings, tmp_path, transport, kind):
    key = settings.connection.api_key
    if kind == "error":
        response = httpx.Response(401, json={"error": {"message": key}})
    elif kind == "sse":
        response = _stream("prefix " + key[:4], key[4:7], key[7:] + " suffix")
    else:
        response = _json("prefix " + key)
    requests = transport(response)
    chunks = []
    with llm.make_client(settings) as client, pytest.raises(llm._CallFailed) as error:
        llm.call_deepseek(client, settings, "question", on_delta=None if kind == "json" else chunks.append)
    assert len(requests) == 1
    assert key not in str(error.value)
    assert key[:4] not in "".join(chunks)
    assert not llm._cache_path(settings, "question").exists()
    assert all(key not in p.read_text() for p in tmp_path.rglob("*") if p.is_file())


def test_cache_isolation(settings):
    connection = settings.connection
    other_host = replace(connection, base_url="https://other.example.org/v1")
    other_model = replace(connection, model="dmodel")
    paths = {
        llm._cache_path(replace(settings, connection=c), "same")
        for c in (connection, other_host, other_model, None)
    }
    assert len(paths) == 4


def test_cli_cache_usage_and_cancellation(settings, monkeypatch):
    calls = []
    stopped = False

    def complete(model, system, prompt, *, timeout, cancelled):
        nonlocal stopped
        calls.append((model, prompt))
        if prompt == "stop":
            stopped = True
            assert cancelled()
            raise llm.codebuddy.CodeBuddyError("已取消")
        return "answer", {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}

    monkeypatch.setattr(llm.codebuddy, "complete", complete)
    cli = replace(settings, connection=CodeBuddyConnection(settings.connection.model), cache_enabled=True)
    assert llm.make_client(cli) is None
    assert llm._cache_path(cli, "same") != llm._cache_path(settings, "same")
    assert llm.call_deepseek_many(None, cli, ["same", "same"]) == ["answer", "answer"]
    assert llm.call_deepseek(None, cli, "same") == "answer"
    assert calls == [(cli.model, "same")]
    assert llm.get_metrics_snapshot()["total_tokens"] == 7
    with pytest.raises(llm.ChatCancelled):
        llm.call_deepseek(None, cli, "stop", cancelled=lambda: stopped)
    assert not llm._cache_path(cli, "stop").exists()
    assert llm.get_metrics_snapshot()["failures"] == 0


def test_probe_is_separate_from_workload(settings, tmp_path, transport):
    requests = transport(_json("OK"))
    before = llm.get_metrics_snapshot()
    assert llm.test_connection(settings.connection) is None
    assert llm.get_metrics_snapshot() == before
    assert not list(tmp_path.iterdir())
    request, = requests
    assert request.url == "https://api.example.org/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer " + settings.connection.api_key
    assert request.extensions["timeout"]["read"] <= 30
    assert json.loads(request.content) == {
        "model": settings.connection.model, "messages": [{"role": "user", "content": "Reply OK."}],
        "max_tokens": 32, "stream": False,
    }


def test_budget_limited_reasoning_probe_is_not_a_valid_task_reply(settings, transport, tmp_path):
    def response():
        return httpx.Response(200, json={"choices": [{
            "message": {"content": None, "reasoning_content": "private reasoning"},
            "finish_reason": "length",
        }]})

    transport(response())
    assert llm.test_connection(settings.connection) is None
    assert not list(tmp_path.iterdir())
    transport(response())
    with llm.make_client(settings) as client, pytest.raises(llm._CallFailed, match="incomplete"):
        llm.call_deepseek(client, settings, "question")
    assert all("private reasoning" not in p.read_text() for p in tmp_path.rglob("*") if p.is_file())


@pytest.mark.parametrize(("finish", "reasoning"), [("stop", "hidden"), ("length", " "), ("length", None)])
def test_probe_requires_content_or_budget_limited_reasoning(settings, transport, finish, reasoning):
    transport(httpx.Response(200, json={"choices": [{
        "message": {"content": "", "reasoning_content": reasoning}, "finish_reason": finish,
    }]}))
    with pytest.raises(llm._CallFailed):
        llm.test_connection(settings.connection)


@pytest.mark.parametrize("status", [200, 307, 401, 429, 503])
def test_probe_does_not_echo_or_replay(settings, tmp_path, transport, status):
    key = settings.connection.api_key
    requests = transport(httpx.Response(
        status, json={"error": {"message": key}}, headers={"Location": "https://other.example.org/"},
    ))
    before = llm.get_metrics_snapshot()
    with pytest.raises(llm._CallFailed) as error:
        llm.test_connection(settings.connection)
    if status != 200:
        assert f"HTTP {status}" in str(error.value)
    assert key not in str(error.value)
    assert len(requests) == 1
    assert llm.get_metrics_snapshot() == before
    assert not list(tmp_path.iterdir())
