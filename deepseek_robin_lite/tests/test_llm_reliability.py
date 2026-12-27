"""Model-client regression tests. All responses are local stand-ins."""

import json
import threading
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

import httpx
import pytest
from openai import APIStatusError

from deepseek_robin_lite import debug_log, llm, qoder
from deepseek_robin_lite.configuration import DeepSeekSettings


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(debug_log, "_log_path", tmp_path / "debug.log")
    llm.reset_metrics()
    yield DeepSeekSettings(
        cache_dir=tmp_path / "cache",
        model="dmodel",
    )
    llm.reset_metrics()


def response(text="answer", finish="stop"):
    return NS(
        choices=[NS(message=NS(content=text), finish_reason=finish)],
        usage=NS(prompt_tokens=3, completion_tokens=2, total_tokens=5),
    )


def client_with(*responses):
    client = Mock()
    client.chat.completions.create.side_effect = responses
    return client


@pytest.mark.parametrize("finish", ["length", "content_filter", None, "tool_calls"])
def test_reject_incomplete_reply_and_account_for_cost(settings, finish):
    client = client_with(response("partial", finish))
    with pytest.raises(RuntimeError, match="incomplete"):
        llm.call_deepseek(client, settings, "question")
    assert not llm._cache_path(settings, "question").exists()
    stats = llm.get_metrics_snapshot()
    assert (stats["total_tokens"], stats["calls"], stats["failures"]) == (5, 1, 1)


@pytest.mark.parametrize("name, model", list(qoder.MODELS.items()))
def test_qoder_transport(settings, monkeypatch, name, model):
    monkeypatch.setenv("OPENAI_API_KEY", "do-not-use")
    monkeypatch.setenv("OPENAI_ORG_ID", "do-not-use")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "do-not-use")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "do-not-use")
    key = Mock(return_value="test-only")
    monkeypatch.setattr(qoder, "read_model_key", key)
    settings.model = name
    requests = []

    def handle(self, request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "model": model,
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            },
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    with llm.make_client(settings) as client:
        assert client.max_retries == 0
        assert client.timeout.read == 1860
        assert not client._client.trust_env
        assert not client._client.follow_redirects
        assert llm.call_deepseek(client, settings, "q", long_response=True) == "ok"
    key.assert_called_once_with(model)
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "http://127.0.0.1:8788/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer test-only"
    assert "do-not-use" not in request.headers.values()
    assert json.loads(request.content) == {
        "model": model,
        "messages": [{"role": "system", "content": llm.SYSTEM_PROMPT},
                     {"role": "user", "content": "q"}],
        "stream": False,
        "max_tokens": settings.max_tokens,
        "timeout_seconds": 1800,
        **({} if name == "minimax" else {"reasoning_effort": "max"}),
    }


def test_no_credentials_for_dry_or_invalid_destination(settings, monkeypatch):
    key = Mock(side_effect=AssertionError("key must not be accessed"))
    monkeypatch.setattr(qoder, "read_model_key", key)
    with llm.make_client(replace(settings, dry_run=True)):
        pass
    with pytest.raises(ValueError):
        llm.make_client(replace(settings, base_url="https://other.invalid"))
    key.assert_not_called()


def test_unexpected_response_model(settings):
    wrong = response()
    wrong.model = "gmodel"
    with pytest.raises(RuntimeError, match="does not match dmodel"):
        llm.call_deepseek(client_with(wrong), settings, "question")
    assert not llm._cache_path(settings, "question").exists()


def test_proxy_timeout_uses_safe_diagnostics_only(settings, monkeypatch):
    monkeypatch.setattr(qoder, "read_model_key", lambda _: "test-only")
    status = Mock()
    request_id = "chatcmpl-12345678-1234-1234-1234-123456789012"

    def handle(self, request):
        status()
        return httpx.Response(
            504,
            json={"error": {
                "code": "request_timeout", "request_id": request_id,
                "message": "private upstream response",
            }},
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    with llm.make_client(settings) as client:
        result = llm.call_deepseek_many(client, settings, ["question"])[0]
    status.assert_called_once()
    assert f"HTTP 504 request_timeout request_id={request_id}" in result
    assert "private" not in result


def test_worker_interrupt_reaches_caller(settings):
    with pytest.raises(KeyboardInterrupt):
        llm.call_deepseek_many(client_with(KeyboardInterrupt()), settings, ["x"])


def test_empty_response_and_blank_cache_are_misses(settings):
    path = llm._cache_path(settings, "question")
    path.parent.mkdir(parents=True)
    path.write_text("  ", encoding="utf-8")
    client = client_with(response(""), response())
    with pytest.raises(RuntimeError, match="empty"):
        llm.call_deepseek(client, settings, "question")
    assert client.chat.completions.create.call_count == 1
    assert llm.call_deepseek(client, settings, "question") == "answer"
    assert llm.call_deepseek(client, settings, "question") == "answer"
    stats = llm.get_metrics_snapshot()
    assert (stats["calls"], stats["retries"], stats["cache_hits"]) == (2, 0, 1)


def test_cache_isolation_and_optional_cache_failure(settings, tmp_path):
    client = client_with(response("first"), response("second"), response("third"))
    assert llm.call_deepseek(client, settings, "q") == "first"
    other = replace(settings, model="gmodel")
    assert llm.call_deepseek(client, other, "q") == "second"
    assert llm._cache_path(settings, "b\nc", "a") != llm._cache_path(settings, "c", "a\nb")
    bad_dir = tmp_path / "file"
    bad_dir.touch()
    assert llm.call_deepseek(client, replace(settings, cache_dir=bad_dir), "q") == "third"


@pytest.mark.parametrize("cache_enabled", [False, True])
def test_failures_do_not_leak_credentials_or_prompts(settings, tmp_path, cache_enabled):
    settings.cache_enabled = cache_enabled
    request = httpx.Request("POST", settings.base_url)
    exc = APIStatusError(
        "Invalid key private-test-credential: sensitive-question",
        response=httpx.Response(401, request=request),
        body=None,
    )
    result = llm.call_deepseek_many(client_with(exc), settings, ["sensitive-question"])[0]
    assert result.startswith("[DeepSeek failure]") and "401" in result
    assert llm.get_metrics_snapshot()["calls"] == 1
    assert settings.cache_dir.exists() == cache_enabled
    records = [p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file()]
    for item in [result, *records]:
        assert "private-test-credential" not in item
        assert "sensitive-question" not in item


def test_dedup_only_when_cache_enabled_and_not_dry(settings):
    client = client_with(response(), response("a"), response("b"))
    assert llm.call_deepseek_many(client, settings, ["x", "x"]) == ["answer", "answer"]
    assert client.chat.completions.create.call_count == 1
    settings.cache_enabled = False
    assert sorted(llm.call_deepseek_many(client, settings, ["y", "y"])) == ["a", "b"]
    settings.dry_run = True
    settings.cache_enabled = True
    assert llm.call_deepseek_many(client, settings, ["x", "x"], ["a", "b"]) == ["a", "b"]


def test_timeout_does_not_start_queued_work_or_publish_late_answer(settings, monkeypatch):
    release = threading.Event()
    workers = []

    def stall(**kwargs):
        workers.append(threading.current_thread())
        release.wait(timeout=2)
        return response("late")

    monkeypatch.setattr(llm, "_CLIENT_TIMEOUT", 0.1)
    settings.max_concurrent_requests = 1
    client = Mock()
    client.chat.completions.create.side_effect = stall
    try:
        results = llm.call_deepseek_many(client, settings, ["slow", "queued"])
    finally:
        release.set()
        for worker in workers:
            worker.join(timeout=1)
    assert all(result.startswith("[DeepSeek failure]") for result in results)
    assert client.chat.completions.create.call_count == 1
    assert not llm._cache_path(settings, "slow").exists()
    assert llm.get_metrics_snapshot()["failures"] == 2


def test_metrics_survive_resume_and_parallel_writes(settings, tmp_path):
    path = tmp_path / "usage.json"
    llm.reset_metrics(path)
    prompts = [str(i) for i in range(20)]
    client = client_with(*(response() for _ in prompts))
    llm.call_deepseek_many(client, settings, prompts)
    llm.reset_metrics(path, resume=True)
    llm.call_deepseek(client, settings, "0")
    stats = json.loads(path.read_text(encoding="utf-8"))
    assert stats == llm.get_metrics_snapshot()
    assert (stats["total_tokens"], stats["cache_hits"]) == (100, 1)
    assert stats["by_model"][settings.model]["calls"] == 20


def _chunk(content=None, *, finish=None, model="dmodel", **delta):
    if content is not None:
        delta["content"] = content
    return {"model": model, "choices": [{"delta": delta, "finish_reason": finish}]}


def _stream(monkeypatch, frames):
    requests = []
    closed = threading.Event()

    class Events(httpx.SyncByteStream):
        def __iter__(self):
            for item in frames:
                if isinstance(item, Exception):
                    raise item
                line = item if isinstance(item, str) else json.dumps(item)
                yield f"data: {line}\n\n".encode()

        def close(self):
            closed.set()

    def handle(self, request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Events())

    monkeypatch.setattr(qoder, "read_model_key", lambda _: "test-only")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return requests, closed


def test_minimax_stream_omits_effort(settings, monkeypatch):
    settings.model = "minimax"
    requests, _ = _stream(monkeypatch, [
        _chunk("ok", model="mmodel"), _chunk(finish="stop", model="mmodel"), "[DONE]",
    ])
    with llm.make_client(settings) as client:
        assert llm.call_deepseek(client, settings, "q", on_delta=Mock()) == "ok"
    assert requests[0]["model"] == "mmodel"
    assert "reasoning_effort" not in requests[0]


def test_qoder_stream_and_replay(settings, monkeypatch):
    deltas = []

    def frames():
        yield _chunk(role="assistant")
        yield {"model": "dmodel", "choices": [], "qoder_progress": {"phase": "thinking"}}
        yield _chunk(reasoning_content="hidden")
        yield _chunk("first")
        assert deltas == ["first"]
        yield _chunk(" second")
        yield _chunk(finish="stop")
        yield {"model": "dmodel", "choices": [], "usage": {"total_tokens": 10}}
        yield "[DONE]"

    requests, closed = _stream(monkeypatch, frames())
    with llm.make_client(settings) as client:
        result = llm.call_deepseek(client, settings, "question", on_delta=deltas.append)
        assert closed.is_set()
        assert result == "first second"
        assert deltas == ["first", " second"]
        assert llm.call_deepseek(client, settings, "question", on_delta=deltas.append) == result
        assert deltas[-1] == result
        dry = replace(settings, dry_run=True)
        assert llm.call_deepseek(client, dry, "question", "dry", on_delta=deltas.append) == "dry"
        assert deltas[-1] == "dry"
    assert len(requests) == 1
    assert requests[0]["stream"] is True
    assert requests[0]["stream_options"] == {"include_usage": True}
    assert requests[0]["timeout_seconds"] == 1800
    assert requests[0]["reasoning_effort"] == "max"
    stats = llm.get_metrics_snapshot()
    assert (stats["total_tokens"], stats["calls"], stats["cache_hits"]) == (10, 1, 1)


@pytest.mark.parametrize("frames", [
    [_chunk("answer"), "[DONE]"],
    [_chunk("answer"), _chunk(finish="stop")],
    [_chunk("answer"), _chunk(finish="length"), "[DONE]"],
    [_chunk(" "), _chunk(finish="stop"), "[DONE]"],
    [_chunk("secret", model="gmodel"), _chunk(finish="stop"), "[DONE]"],
    [_chunk("answer"), _chunk(finish="stop"), _chunk("secret"), "[DONE]"],
    [_chunk("answer"), {"error": {"message": "secret"}}, "[DONE]"],
    [_chunk("answer"), httpx.ReadError("secret")],
    [_chunk("answer"), "secret", "[DONE]"],
])
def test_incomplete_or_failed_stream_is_not_saved(settings, monkeypatch, frames, tmp_path):
    requests, closed = _stream(monkeypatch, frames)
    deltas = []
    with llm.make_client(settings) as client, pytest.raises(RuntimeError) as error:
        llm.call_deepseek(client, settings, "question", on_delta=deltas.append)
    assert closed.is_set() and len(requests) == 1
    assert not llm._cache_path(settings, "question").exists()
    assert llm.get_metrics_snapshot()["failures"] == 1
    assert "secret" not in str(error.value)
    assert "secret" not in deltas
    assert all("secret" not in f.read_text() for f in tmp_path.rglob("*") if f.is_file())


def test_stream_heartbeat_detects_cancellation(settings, monkeypatch):
    cancelled = threading.Event()

    def frames():
        yield _chunk("start")
        cancelled.set()
        yield {"model": "dmodel", "choices": [], "qoder_progress": {"phase": "thinking"}}
        pytest.fail("read beyond cancelled stream")

    requests, closed = _stream(monkeypatch, frames())
    deltas = []
    with llm.make_client(settings) as client, pytest.raises(llm.ChatCancelled):
        llm.call_deepseek(
            client, settings, "question", on_delta=deltas.append, cancelled=cancelled.is_set
        )
    assert closed.is_set() and len(requests) == 1
    assert deltas == ["start"]
    assert not settings.cache_dir.exists()
    assert llm.get_metrics_snapshot()["failures"] == 0


def test_cancel_before_stream_skips_request(settings):
    client = Mock()
    with pytest.raises(llm.ChatCancelled):
        llm.call_deepseek(client, settings, "q", on_delta=Mock(), cancelled=lambda: True)
    assert not client.mock_calls
    assert llm.get_metrics_snapshot()["calls"] == 0


def test_stop_from_delta_closes_without_waiting_for_next_line(settings, monkeypatch):
    cancelled = threading.Event()

    def frames():
        yield _chunk("start")
        pytest.fail("must stop as soon as callback signals cancellation")

    _, closed = _stream(monkeypatch, frames())
    with llm.make_client(settings) as client, pytest.raises(llm.ChatCancelled):
        llm.call_deepseek(
            client, settings, "question",
            on_delta=lambda _: cancelled.set(), cancelled=cancelled.is_set,
        )
    assert closed.is_set()
    assert not settings.cache_dir.exists()
    assert llm.get_metrics_snapshot()["failures"] == 0


def test_stream_timeout_keeps_safe_diagnostics(settings, monkeypatch):
    request_id = "chatcmpl-12345678-1234-1234-1234-123456789012"
    requests, closed = _stream(monkeypatch, [
        _chunk("partial"),
        {"error": {"message": "sensitive", "code": "request_timeout", "request_id": request_id}},
    ])
    with llm.make_client(settings) as client, pytest.raises(RuntimeError) as error:
        llm.call_deepseek(client, settings, "q", on_delta=Mock())
    assert "sensitive" not in str(error.value)
    assert f"request_timeout request_id={request_id}" in str(error.value)
    assert closed.is_set() and len(requests) == 1
