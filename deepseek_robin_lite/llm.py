"""Local Qoder, WorkBuddy Code and OpenAI-compatible chat completions."""

from __future__ import annotations

import hashlib
import json
import queue
import re
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from openai import APIStatusError, OpenAI

from deepseek_robin_lite import codebuddy
from deepseek_robin_lite.configuration import DeepSeekSettings
from deepseek_robin_lite.connections import ApiConnection, CodeBuddyConnection, ModelConnection
from deepseek_robin_lite.debug_log import log_warning
from deepseek_robin_lite.prompts import SYSTEM_PROMPT
from deepseek_robin_lite.qoder import MODELS, normalize_model


_PROXY_TIMEOUT = 1800
_CLIENT_TIMEOUT = _PROXY_TIMEOUT + 60
_metrics_lock = threading.Lock()
_response_lock = threading.Lock()
_counters = (
    "calls", "cache_hits", "prompt_tokens", "completion_tokens", "total_tokens",
    "failures", "retries",
)
_metrics: dict[str, Any] = {**dict.fromkeys(_counters, 0), "by_model": {}}
_metrics_path: Path | None = None


def reasoning_effort(settings: DeepSeekSettings) -> str | None:
    if settings.connection is not None or settings.model.strip().lower() in ("minimax", MODELS["minimax"]):
        return None
    return "max"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", newline="", delete=False
    )
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write(text)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_metrics(path: Path) -> dict[str, Any]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            raise ValueError
        result: dict[str, Any] = {name: int(saved.get(name, 0)) for name in _counters}
        result["by_model"] = {
            model: {
                name: int(counts.get(name, 0))
                for name in ("prompt", "completion", "total", "calls")
            }
            for model, counts in saved.get("by_model", {}).items()
        }
        return result
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        log_warning("Cannot restore run_metrics.json; starting fresh counters.")
        return {}


def reset_metrics(
    metrics_path: str | Path | None = None, *, resume: bool = False
) -> None:
    global _metrics_path
    with _metrics_lock:
        _metrics_path = Path(metrics_path) if metrics_path else None
        _metrics.clear()
        _metrics.update(dict.fromkeys(_counters, 0))
        _metrics["by_model"] = {}
        if resume and _metrics_path:
            _metrics.update(_read_metrics(_metrics_path))
    _persist_metrics()


def get_metrics_snapshot() -> dict[str, Any]:
    with _metrics_lock:
        return json.loads(json.dumps(_metrics, sort_keys=True))


def _persist_metrics() -> None:
    with _metrics_lock, suppress(OSError):
        if _metrics_path is not None:
            _atomic_write(_metrics_path, json.dumps(_metrics, indent=2, sort_keys=True))


def _record(field_name: str, amount: int = 1) -> None:
    with _metrics_lock:
        _metrics[field_name] = _metrics.get(field_name, 0) + amount
    _persist_metrics()


def _record_usage(model: str, usage: Any) -> None:
    try:
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", None) or prompt_tokens + completion_tokens)
    except (TypeError, ValueError, OverflowError):
        log_warning("Model returned unreadable token counts; usage not available.")
        prompt_tokens = completion_tokens = total_tokens = 0
    with _metrics_lock:
        _metrics["prompt_tokens"] += prompt_tokens
        _metrics["completion_tokens"] += completion_tokens
        _metrics["total_tokens"] += total_tokens
        bucket = _metrics["by_model"].setdefault(
            model, {"prompt": 0, "completion": 0, "total": 0, "calls": 0}
        )
        bucket["prompt"] += prompt_tokens
        bucket["completion"] += completion_tokens
        bucket["total"] += total_tokens
        bucket["calls"] += 1
    _persist_metrics()


def make_client(settings: DeepSeekSettings) -> OpenAI | None:
    if isinstance(settings.connection, CodeBuddyConnection):
        settings.validate()
        return None
    return _make_client(settings, httpx.Timeout(_CLIENT_TIMEOUT, connect=10, write=30, pool=10))


def _make_client(settings: DeepSeekSettings, timeout: httpx.Timeout) -> OpenAI:
    from .qoder import read_model_key

    settings.validate()
    if isinstance(settings.connection, CodeBuddyConnection):
        raise ValueError("WorkBuddy CLI does not use an HTTP client")
    if settings.dry_run:
        api_key = "dry-run"
    elif settings.connection is not None:
        api_key = settings.connection.api_key
    else:
        api_key = read_model_key(settings.model)
    return OpenAI(
        api_key=api_key,
        organization="",
        project="",
        webhook_secret="",
        base_url=settings.base_url,
        timeout=timeout,
        max_retries=0,
        http_client=httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False),
    )


def _cache_path(
    settings: DeepSeekSettings,
    prompt: str,
    system_prompt: str = SYSTEM_PROMPT,
) -> Path:
    connection = settings.connection
    if connection is None:
        route = ["qoder-v1", settings.dry_run, settings.base_url,
                 normalize_model(settings.model), reasoning_effort(settings)]
    else:
        kind = "workbuddy-cli-v1" if isinstance(connection, CodeBuddyConnection) else "openai-compatible-v1"
        route = [kind, settings.dry_run, connection.base_url, connection.model]
    key = json.dumps([*route, settings.max_tokens, system_prompt, prompt], ensure_ascii=False)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return Path(settings.cache_dir) / f"{digest}.md"


def discard_cached_response(
    settings: DeepSeekSettings,
    prompt: str,
    response: str,
    *,
    system_prompt: str | None = None,
) -> bool:
    """Forget a rejected draft, without dropping a different or newer response."""
    if not settings.cache_enabled or settings.dry_run:
        return False
    path = _cache_path(settings, prompt, system_prompt or SYSTEM_PROMPT)
    try:
        with _response_lock:
            if path.read_bytes() != response.encode("utf-8"):
                return False
            path.unlink()
            return True
    except FileNotFoundError:
        return False
    except (OSError, UnicodeError):
        log_warning("Cannot clear invalid model cache; disable prompt caching before resuming.")
        return False


def _diagnostics(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    reason = ""
    code = body.get("code")
    request_id = body.get("request_id")
    if code in ("request_timeout", "upstream_connect_failed", "sdk_result_error", "upstream_error"):
        reason += f" {code}"
    if isinstance(request_id, str) and re.fullmatch(r"chatcmpl-[0-9a-f-]{36}", request_id):
        reason += f" request_id={request_id}"
    return reason


def _safe_error(exc: Exception, *, external: bool = False) -> str:
    # SDK exception messages can contain echoed prompts or authorization headers.
    if isinstance(exc, APIStatusError):
        details = _diagnostics(exc.body) if not external and exc.status_code >= 500 else ""
        return f"HTTP {exc.status_code}{details}"
    return type(exc).__name__


def _provider_name(connection: ModelConnection | None) -> str:
    if isinstance(connection, CodeBuddyConnection):
        return "WorkBuddy"
    return "API" if connection is not None else "Qoder"


def _save_failure(settings: DeepSeekSettings, path: Path, reason: str) -> None:
    _record("failures")
    provider = _provider_name(settings.connection)
    log_warning(f"{provider} {settings.model}: {reason}", echo=False)
    if settings.cache_enabled:
        with suppress(OSError):
            _atomic_write(
                path.parent / "failures" / f"{path.stem}.json",
                json.dumps({"model": settings.model, "error": reason}),
            )


class _CallFailed(RuntimeError):
    """Safe to display: contains no message supplied by a remote endpoint."""


def test_connection(connection: ModelConnection) -> None:
    """One bounded, uncached request with no user context or research metrics."""
    if isinstance(connection, CodeBuddyConnection):
        codebuddy.complete(connection.model, "Respond with OK only.", "Reply OK.", timeout=60)
        return
    settings = DeepSeekSettings(connection=connection)
    try:
        with _make_client(settings, httpx.Timeout(30, connect=5, write=5, pool=5)) as client:
            response = client.chat.completions.create(
                model=settings.model, messages=[{"role": "user", "content": "Reply OK."}],
                max_tokens=32, stream=False,
            )
            if getattr(response, "error", None) is not None:
                raise ValueError
            choice = response.choices[0]
            content = choice.message.content
            # A reasoning model may spend this small probe budget before its
            # first answer token. Never publish or persist that reasoning.
            if choice.finish_reason == "length" and (
                content is None or isinstance(content, str) and not content.strip()
            ):
                content = getattr(choice.message, "reasoning_content", None)
            if (choice.finish_reason not in ("stop", "length") or not isinstance(content, str)
                    or not content.strip() or connection.api_key in content):
                raise ValueError
    except Exception as exc:
        raise _CallFailed(f"API connection test failed: {_safe_error(exc, external=True)}") from None


class ChatCancelled(RuntimeError):
    """The user stopped a chat response, not an upstream model failure."""


def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise ChatCancelled("Chat cancelled")


def _safe_prefix(text: str, secret: str) -> tuple[str, str]:
    """Hold back only a possible key prefix split across multiple stream frames."""
    if secret in text:
        raise _CallFailed("unsafe API response")
    start = max(0, len(text) - len(secret) + 1)
    while (start := text.find(secret[0], start)) != -1:
        if secret.startswith(text[start:]):
            return text[:start], text[start:]
        start += 1
    return text, ""


def _stream_chat(
    client: OpenAI,
    params: dict[str, Any],
    on_delta: Callable[[str], None],
    cancelled: Callable[[], bool] | None,
    connection: ApiConnection | None = None,
) -> tuple[str, str | None, Any]:
    # Qoder emits one JSON object per SSE data line. The SDK's parsed stream
    # consumes [DONE], making clean completion indistinguishable from EOF.
    deadline = time.monotonic() + _CLIENT_TIMEOUT
    parts: list[str] = []
    pending = ""
    finish = None
    usage = None
    options = {"stream_options": {"include_usage": True}} if connection is None else {}
    with client.chat.completions.with_streaming_response.create(
        **params, stream=True, **options,
    ) as response:
        # Some compatible gateways always return a single JSON document.
        # Handle it in place, without replaying a potentially billable request.
        if connection is not None and "application/json" in response.headers.get("content-type", "").lower():
            body = response.json()
            if "error" in body:
                raise _CallFailed("API returned an error")
            choice = body["choices"][0]
            text = choice["message"]["content"]
            finish = choice["finish_reason"]
            if not isinstance(text, str) or connection.api_key in text:
                raise _CallFailed("invalid API response")
            _check_cancelled(cancelled)
            if finish == "stop" and text.strip():
                on_delta(text)
            return text, finish, SimpleNamespace(**(body.get("usage") or {}))
        for line in response.iter_lines():
            _check_cancelled(cancelled)
            if time.monotonic() >= deadline:
                raise TimeoutError
            if not line or line.startswith(":"):
                continue
            if connection is not None and line.startswith(("event:", "id:", "retry:")):
                continue
            if not line.startswith("data:"):
                raise _CallFailed("invalid stream frame")
            data = line[5:].strip()
            if data == "[DONE]":
                if pending and finish == "stop":
                    on_delta(pending)
                return "".join(parts), finish, usage
            frame = json.loads(data)
            if not isinstance(frame, dict):
                raise _CallFailed("invalid stream frame")
            if "error" in frame:
                details = _diagnostics(frame["error"]) if connection is None else ""
                raise _CallFailed("stream returned an error" + details)
            if connection is None and frame.get("model") != params["model"]:
                raise _CallFailed("unexpected response model")
            if connection is None and "qoder_progress" in frame:
                continue
            if isinstance(frame.get("usage"), dict):
                usage = SimpleNamespace(**frame["usage"])
            choices = frame.get("choices")
            if not choices:
                continue
            if finish is not None or len(choices) != 1:
                raise _CallFailed("unexpected stream choice")
            choice = choices[0]
            finish = choice.get("finish_reason")
            content = (choice.get("delta") or {}).get("content")
            if content is not None and not isinstance(content, str):
                raise _CallFailed("invalid stream content")
            if content:
                parts.append(content)
                if connection is not None:
                    content, pending = _safe_prefix(pending + content, connection.api_key)
                if content:
                    on_delta(content)
                _check_cancelled(cancelled)
        _check_cancelled(cancelled)
        raise _CallFailed("stream ended before [DONE]")


_worker_state = threading.local()


def call_deepseek(
    client: OpenAI | None,
    settings: DeepSeekSettings,
    prompt: str,
    dry_run_response: str | None = None,
    *,
    long_response: bool = False,
    system_prompt: str | None = None,
    on_delta: Callable[[str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> str:
    """Stream provisional answer text to on_delta; only the return value is final."""
    settings.validate()
    _check_cancelled(cancelled)
    if settings.dry_run:
        dry = dry_run_response or "[DRY RUN]\n\n" + prompt
        if on_delta is not None:
            on_delta(dry)
            _check_cancelled(cancelled)
        return dry

    effective_system = system_prompt or SYSTEM_PROMPT
    external = settings.connection is not None
    provider = _provider_name(settings.connection)
    path = _cache_path(settings, prompt, effective_system)
    if settings.cache_enabled:
        cached = ""
        with suppress(OSError, UnicodeError):
            cached = path.read_bytes().decode("utf-8")
        if cached.strip() and (not isinstance(settings.connection, ApiConnection)
                               or settings.connection.api_key not in cached):
            _record("cache_hits")
            if on_delta is not None:
                on_delta(cached)
                _check_cancelled(cancelled)
            return cached

    # Do not replay ambiguous requests to either provider.
    worker_cancelled = getattr(_worker_state, "cancelled", None)
    if worker_cancelled and worker_cancelled.is_set():
        raise _CallFailed(f"{provider} request cancelled")
    params = dict(
        model=settings.model,
        messages=[
            {"role": "system", "content": effective_system},
            {"role": "user", "content": prompt},
        ],
        max_tokens=settings.max_tokens,
    )
    if not external:
        params["extra_body"] = {"timeout_seconds": _PROXY_TIMEOUT}
        effort = reasoning_effort(settings)
        if effort is not None:
            params["extra_body"]["reasoning_effort"] = effort
    _record("calls")
    response_model = settings.model
    try:
        if isinstance(settings.connection, CodeBuddyConnection):
            text, counts = codebuddy.complete(
                settings.model, effective_system, prompt, timeout=_CLIENT_TIMEOUT,
                cancelled=lambda: bool((cancelled and cancelled()) or (worker_cancelled and worker_cancelled.is_set())),
            )
            _check_cancelled(cancelled)
            finish, usage = "stop", SimpleNamespace(**counts)
            if on_delta is not None:
                on_delta(text)
        elif client is None:
            raise _CallFailed("Missing HTTP client")
        elif on_delta is not None:
            text, finish, usage = _stream_chat(client, params, on_delta, cancelled, settings.connection)
        else:
            response = client.chat.completions.create(**params, stream=False)
            if external and getattr(response, "error", None) is not None:
                raise _CallFailed("API returned an error")
            response_model = getattr(response, "model", settings.model)
            usage = getattr(response, "usage", None)
            choices = getattr(response, "choices", None) or []
            choice = choices[0] if choices else None
            finish = getattr(choice, "finish_reason", None)
            text = getattr(getattr(choice, "message", None), "content", None)
            if external and isinstance(text, str) and settings.connection.api_key in text:
                raise _CallFailed("unsafe API response")
    except ChatCancelled:
        raise
    except Exception as exc:
        _check_cancelled(cancelled)
        if worker_cancelled and worker_cancelled.is_set():
            raise _CallFailed(f"{provider} request cancelled") from None
        reason = str(exc) if isinstance(exc, (_CallFailed, codebuddy.CodeBuddyError)) else _safe_error(exc, external=external)
        _save_failure(settings, path, reason)
        raise _CallFailed(f"{provider} {settings.model} failed: {reason}") from None

    _check_cancelled(cancelled)
    if worker_cancelled and worker_cancelled.is_set():
        raise _CallFailed(f"{provider} request cancelled")
    _record_usage(settings.model, usage)
    if not external and response_model != settings.model:
        _save_failure(settings, path, "unexpected response model")
        raise _CallFailed(f"Qoder response model does not match {settings.model}")
    if finish != "stop" or not isinstance(text, str) or not text.strip():
        if finish in ("length", "tool_calls", "content_filter"):
            reason = f"incomplete response ({finish})"
        else:
            reason = "empty or incomplete response"
        _save_failure(settings, path, reason)
        raise _CallFailed(f"{provider} {settings.model}: {reason}")

    if settings.cache_enabled:
        try:
            with _response_lock:
                _atomic_write(path, text)
        except OSError:
            log_warning("Cannot write model cache; keeping the completed response.")
    return text


def call_deepseek_many(
    client: OpenAI | None,
    settings: DeepSeekSettings,
    prompts: list[str],
    dry_run_responses: list[str | None] | None = None,
    *,
    long_response: bool = False,
) -> list[str]:
    """Preserve input order and isolate failures using the legacy failure marker."""
    settings.validate()
    if dry_run_responses is None:
        dry_run_responses = [None] * len(prompts)
    if len(dry_run_responses) != len(prompts):
        raise ValueError("dry_run_responses length must match prompts length")

    # Only collapse identical requests when the caller opted into prompt reuse.
    if settings.cache_enabled and not settings.dry_run:
        first: dict[str, int] = {}
        indices = [first.setdefault(prompt, i) for i, prompt in enumerate(prompts)]
    else:
        indices = list(range(len(prompts)))
    waiting = iter(dict.fromkeys(indices))
    results: dict[int, str] = {}
    completed: queue.Queue[tuple[int, str | BaseException]] = queue.Queue()
    pending: dict[int, tuple[float, threading.Event]] = {}
    slots = settings.max_concurrent_requests
    prefix = "[DeepSeek failure] "
    external = settings.connection is not None
    provider = _provider_name(settings.connection)

    def request(idx: int, cancelled: threading.Event) -> None:
        _worker_state.cancelled = cancelled
        try:
            answer = call_deepseek(
                client, settings, prompts[idx], dry_run_response=dry_run_responses[idx],
                long_response=long_response,
            )
        except _CallFailed as exc:
            answer = prefix + str(exc)
        except Exception as exc:
            if not cancelled.is_set():
                _record("failures")
            answer = prefix + f"{provider}: " + _safe_error(exc, external=external)
        except BaseException as exc:
            # Deliver process control signals to the caller instead of
            # leaving it blocked on an abandoned queue until the deadline.
            completed.put((idx, exc))
            return
        completed.put((idx, answer))

    # Only the coordinator publishes results. A timed-out daemon must not
    # start queued jobs, overwrite a timeout or trigger a duplicate request.
    try:
        while True:
            while len(pending) < slots:
                idx = next(waiting, None)
                if idx is None:
                    break
                cancelled = threading.Event()
                pending[idx] = (time.monotonic() + _CLIENT_TIMEOUT, cancelled)
                threading.Thread(
                    target=request, args=(idx, cancelled), name="robin-llm-worker", daemon=True
                ).start()
            if not pending:
                break
            deadline = min(end for end, _ in pending.values())
            try:
                idx, answer = completed.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                now = time.monotonic()
                for i, (end, cancelled) in list(pending.items()):
                    if now >= end:
                        cancelled.set()
                        del pending[i]
                        slots -= 1
                        results[i] = prefix + f"{provider} request timed out"
                        _record("failures")
                        log_warning(f"{provider} prompt {i + 1}/{len(prompts)} timed out; not replayed")
            else:
                if pending.pop(idx, None) is not None:
                    if isinstance(answer, BaseException):
                        raise answer
                    results[idx] = answer
        for i in waiting:
            results[i] = prefix + f"{provider} request skipped: all workers timed out"
            _record("failures")
    finally:
        for _, cancelled in pending.values():
            cancelled.set()
    return [results[i] for i in indices]


def parse_json_strict(text: str) -> Any:
    """Parse JSON with json-repair fallback. Never raises - returns {} on total failure."""

    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    try:
        from json_repair import repair_json  # type: ignore[import-not-found]

        repaired = repair_json(stripped, return_objects=True)
        if repaired:
            return repaired
    except ImportError:
        pass
    # Fallback to existing util semantics
    from deepseek_robin_lite.utils import extract_json_payload

    try:
        return extract_json_payload(text)
    except ValueError:
        return {}


def parse_json_with_model(text: str, model_cls):
    """Validate JSON against a pydantic model. Returns None on failure."""

    payload = parse_json_strict(text)
    if not payload:
        return None
    try:
        return model_cls.model_validate(payload)
    except Exception:  # noqa: BLE001
        return None
