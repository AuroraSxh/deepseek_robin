"""DeepSeek chat client wrapper with hardened retry/cache/metrics (P2-7)."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import threading
import time
import queue
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)

from deepseek_robin_lite.configuration import DeepSeekSettings
from deepseek_robin_lite.debug_log import log_exception, log_info, log_warning
from deepseek_robin_lite.prompts import SYSTEM_PROMPT


_metrics_lock = threading.Lock()
_metrics: dict[str, Any] = {
    "calls": 0,
    "cache_hits": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "total_tokens": 0,
    "failures": 0,
    "retries": 0,
    "by_model": {},
}
_metrics_path: Path | None = None


def reset_metrics(metrics_path: str | Path | None = None) -> None:
    global _metrics_path
    with _metrics_lock:
        _metrics["calls"] = 0
        _metrics["cache_hits"] = 0
        _metrics["prompt_tokens"] = 0
        _metrics["completion_tokens"] = 0
        _metrics["total_tokens"] = 0
        _metrics["failures"] = 0
        _metrics["retries"] = 0
        _metrics["by_model"] = {}
    _metrics_path = Path(metrics_path) if metrics_path else None
    _persist_metrics()


def get_metrics_snapshot() -> dict[str, Any]:
    with _metrics_lock:
        return json.loads(json.dumps(_metrics, sort_keys=True))


def _persist_metrics() -> None:
    if _metrics_path is None:
        return
    with suppress(OSError):
        _metrics_path.parent.mkdir(parents=True, exist_ok=True)
        _metrics_path.write_text(
            json.dumps(_metrics, indent=2, sort_keys=True),
            encoding="utf-8",
        )


def _record(field_name: str, amount: int = 1) -> None:
    with _metrics_lock:
        _metrics[field_name] = _metrics.get(field_name, 0) + amount
    _persist_metrics()


def _record_usage(model: str, usage: Any) -> None:
    if usage is None:
        return
    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    total_tokens = int(
        getattr(usage, "total_tokens", prompt_tokens + completion_tokens) or 0
    )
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


def make_client(settings: DeepSeekSettings) -> OpenAI:
    api_key = settings.api_key or os.getenv("DEEPSEEK_API_KEY")
    if not api_key and not settings.dry_run:
        raise ValueError(
            "DEEPSEEK_API_KEY is missing. Set it in .env or the notebook input cell."
        )
    read_timeout = settings.read_timeout if settings.read_timeout is not None else settings.timeout
    timeout = httpx.Timeout(
        read_timeout,
        connect=settings.connect_timeout,
        write=settings.write_timeout,
        pool=settings.pool_timeout,
    )
    return OpenAI(
        api_key=api_key or "dry-run",
        base_url=settings.base_url,
        timeout=timeout,
        max_retries=0,  # we own the retry policy
    )


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, (RateLimitError, APITimeoutError, APIConnectionError)):
        return True
    if isinstance(exc, APIStatusError):
        status = getattr(exc, "status_code", None) or 0
        return status == 429 or 500 <= status < 600
    # ``httpx.TransportError`` covers RemoteProtocolError ("peer closed connection
    # without sending complete message body"), ReadError, WriteError, ConnectError,
    # PoolTimeout, and protocol/network errors during streaming.
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.TransportError, ConnectionError)):
        return True
    return False


def _stream_chat(
    client: OpenAI,
    model: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    seed: int | None,
) -> tuple[str, Any]:
    kwargs: dict[str, Any] = dict(
        model=model,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        stream=True,
    )
    if seed is not None:
        kwargs["seed"] = seed
    # DeepSeek mirrors OpenAI's chat streaming; request usage in final frame.
    try:
        kwargs["stream_options"] = {"include_usage": True}
    except Exception:  # pragma: no cover - defensive
        pass

    stream = client.chat.completions.create(**kwargs)
    chunks: list[str] = []
    usage = None
    for chunk in stream:
        choices = getattr(chunk, "choices", None) or []
        if choices:
            delta = getattr(choices[0], "delta", None)
            if delta is not None:
                content = getattr(delta, "content", None)
                if content:
                    chunks.append(content)
        chunk_usage = getattr(chunk, "usage", None)
        if chunk_usage is not None:
            usage = chunk_usage
    return "".join(chunks), usage


def _save_failure(
    settings: DeepSeekSettings,
    prompt: str,
    system_prompt: str,
    error: Exception | None,
) -> None:
    failures_dir = Path(settings.cache_dir) / "failures"
    failures_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256((system_prompt + "\n" + prompt).encode("utf-8")).hexdigest()[:16]
    payload = {
        "model": settings.model,
        "error": repr(error) if error else "unknown",
        "system_prompt_preview": system_prompt[:1000],
        "prompt_preview": prompt[:5000],
    }
    with suppress(OSError):
        failures_dir.joinpath(f"{digest}.json").write_text(
            json.dumps(payload, indent=2), encoding="utf-8"
        )


def _cache_path(
    settings: DeepSeekSettings,
    prompt: str,
    system_prompt: str = SYSTEM_PROMPT,
) -> Path:
    seed = "" if settings.seed is None else str(settings.seed)
    key = "\n".join(
        [
            settings.base_url,
            settings.model,
            str(settings.temperature),
            str(settings.max_tokens),
            seed,
            system_prompt,
            prompt,
        ]
    )
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return Path(settings.cache_dir) / f"{digest}.md"


def call_deepseek(
    client: OpenAI,
    settings: DeepSeekSettings,
    prompt: str,
    dry_run_response: str | None = None,
    *,
    long_response: bool = False,
    system_prompt: str | None = None,
) -> str:
    if settings.dry_run:
        return dry_run_response or "[DRY RUN]\n\n" + prompt

    effective_system = system_prompt or SYSTEM_PROMPT
    cache_path = _cache_path(settings, prompt, effective_system)
    if settings.cache_enabled and cache_path.exists():
        _record("cache_hits")
        return cache_path.read_text(encoding="utf-8")

    seed = settings.seed
    threshold = max(1, settings.long_output_token_threshold)
    use_stream = bool(settings.stream_long_outputs) and (
        long_response or settings.max_tokens >= threshold
    )

    active_client = client
    if long_response:
        long_timeout = httpx.Timeout(
            settings.long_read_timeout,
            connect=settings.connect_timeout,
            write=settings.write_timeout,
            pool=settings.pool_timeout,
        )
        active_client = client.with_options(timeout=long_timeout)

    messages = [
        {"role": "system", "content": effective_system},
        {"role": "user", "content": prompt},
    ]

    last_error: Exception | None = None
    retries = max(1, settings.retries)
    base_sleep = max(0.5, float(settings.retry_sleep_seconds))
    for attempt in range(1, retries + 1):
        _record("calls")
        try:
            if use_stream:
                text, usage = _stream_chat(
                    active_client,
                    settings.model,
                    messages,
                    settings.temperature,
                    settings.max_tokens,
                    seed,
                )
            else:
                kwargs: dict[str, Any] = dict(
                    model=settings.model,
                    messages=messages,
                    temperature=settings.temperature,
                    max_tokens=settings.max_tokens,
                )
                if seed is not None:
                    kwargs["seed"] = seed
                response = active_client.chat.completions.create(**kwargs)
                text = response.choices[0].message.content or ""
                usage = getattr(response, "usage", None)

            if text.strip():
                _record_usage(settings.model, usage)
                if settings.cache_enabled:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_text(text, encoding="utf-8")
                return text
            last_error = RuntimeError("DeepSeek returned an empty response")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            retryable = _is_retryable(exc)
            # v2.1.4: log every attempt so callers can correlate retries.
            log_warning(
                f"call_deepseek attempt {attempt}/{retries} failed: "
                f"{type(exc).__name__}: {exc} (retryable={retryable})",
                echo=False,
            )
            if not retryable:
                break

        if attempt < retries:
            jitter = random.uniform(0.0, base_sleep * 0.5)
            sleep_seconds = min(base_sleep * (2 ** (attempt - 1)) + jitter, 60.0)
            _record("retries")
            time.sleep(sleep_seconds)

    _record("failures")
    _save_failure(settings, prompt, effective_system, last_error)
    if last_error is not None:
        log_exception(
            f"call_deepseek: gave up after {retries} attempts", last_error, echo=False
        )
    raise RuntimeError(
        f"DeepSeek call failed after {retries} attempts: {last_error}"
    )


def call_deepseek_many(
    client: OpenAI,
    settings: DeepSeekSettings,
    prompts: list[str],
    dry_run_responses: list[str | None] | None = None,
    *,
    long_response: bool = False,
) -> list[str]:
    """Run prompts in parallel; per-prompt failures are captured as error
    placeholders so a single bad call cannot kill the whole batch.

    Callers see a string that begins with ``"[DeepSeek failure]"`` and contains
    the exception message; downstream JSON parsers will route this to their
    error CSVs.
    """

    if not prompts:
        return []
    dry_run_responses = dry_run_responses or [None] * len(prompts)
    if len(dry_run_responses) != len(prompts):
        raise ValueError("dry_run_responses length must match prompts length")

    def _safe_call(prompt: str, dry: str | None, label: str) -> str:
        try:
            return call_deepseek(
                client,
                settings,
                prompt,
                dry_run_response=dry,
                long_response=long_response,
            )
        except Exception as exc:  # noqa: BLE001
            log_exception(f"call_deepseek_many: {label}", exc, echo=False)
            return f"[DeepSeek failure] {type(exc).__name__}: {exc}"

    # v2.1.4 (post-codex review): always run prompts through a queue of
    # *daemon* threads — never ``ThreadPoolExecutor`` — so a worker that
    # deadlocks on a stuck socket cannot keep the process from exiting.
    #
    # codex review of the initial v2.1.4 patch (2026-05-27) called out two
    # latent hangs in the previous ThreadPoolExecutor + future.result(timeout)
    # design:
    #   * ``future.cancel()`` is a no-op once a worker has started running,
    #     so a serial-retry fallback would happily return while the original
    #     worker stayed wedged on its httpx socket.
    #   * The ``with ThreadPoolExecutor(...)`` block calls ``shutdown(wait=True)``
    #     on exit and blocks the main thread waiting for that wedged worker.
    # The fix is to keep concurrency entirely outside the executor abstraction:
    # spawn N daemon threads, drain a Queue, watch each slot with a wall
    # clock, and *abandon* hung threads when the budget elapses. Daemon
    # threads die when the interpreter exits — no join, no hang.
    if settings.max_concurrent_requests <= 1 or len(prompts) == 1:
        results: list[str] = []
        for idx, (prompt, dry) in enumerate(zip(prompts, dry_run_responses, strict=True), start=1):
            results.append(_safe_call(prompt, dry, f"prompt {idx}/{len(prompts)}"))
        return results

    # codex P2: pick the budget the same way ``make_client`` picks the
    # request timeout — ``read_timeout`` is the override, ``settings.timeout``
    # is the default. Falling back to a hard-coded 180s ignored the user's
    # configured wall clock and made the watchdog much less aggressive than
    # the user had asked for.
    raw_timeout = settings.long_read_timeout if long_response else settings.read_timeout
    if raw_timeout is None:
        raw_timeout = settings.timeout
    base_timeout = float(raw_timeout) if raw_timeout else 120.0
    per_call_budget = max(30.0, base_timeout * float(max(1, settings.retries)) + 15.0)

    max_workers = min(settings.max_concurrent_requests, len(prompts))
    log_info(
        f"call_deepseek_many: dispatching {len(prompts)} prompt(s) on {max_workers} daemon worker(s), "
        f"per-call budget {per_call_budget:.0f}s"
    )

    work_queue: queue.Queue[tuple[int, str, str | None]] = queue.Queue()
    for idx, (prompt, dry) in enumerate(zip(prompts, dry_run_responses, strict=True)):
        work_queue.put((idx, prompt, dry))

    start_time = time.monotonic()
    results = ["__PENDING__"] * len(prompts)
    finished_at: list[float | None] = [None] * len(prompts)
    completion = threading.Event()
    completed = [0]
    completed_lock = threading.Lock()

    def _worker() -> None:
        while True:
            try:
                idx, prompt, dry = work_queue.get_nowait()
            except queue.Empty:
                return
            try:
                results[idx] = _safe_call(
                    prompt, dry, f"prompt {idx + 1}/{len(prompts)}"
                )
            finally:
                finished_at[idx] = time.monotonic()
                with completed_lock:
                    completed[0] += 1
                    if completed[0] >= len(prompts):
                        completion.set()

    for _ in range(max_workers):
        t = threading.Thread(
            target=_worker, name="robin-llm-worker", daemon=True
        )
        t.start()

    # Wait for completion or for *any* slot to exceed its per-call budget.
    # We sample every second so a wedged worker is noticed promptly, but we
    # never block waiting on a join() — daemon threads will be reaped by
    # the interpreter.
    deadline = time.monotonic() + per_call_budget * float(len(prompts))
    poll_interval = 1.0
    while not completion.is_set():
        if completion.wait(timeout=poll_interval):
            break
        now = time.monotonic()
        if now > deadline:
            break
        # If a worker started a call but never finished within the budget,
        # mark its slot as a placeholder so callers can stop waiting.
        # We approximate "when did this call start" with the queue-drain
        # ordering: if results[idx] is still pending and the worker pool
        # has been idle for longer than per_call_budget on this slot, give
        # up on it.
        for idx in range(len(prompts)):
            if results[idx] != "__PENDING__":
                continue
            # Each slot gets per_call_budget *from the time the worker pool
            # could have started on it*. We approximate that as
            # max(start_time, last prior completion) — i.e. the slot
            # nominally became active when the previous one finished (since
            # workers consume the queue in order under low concurrency)
            # but no sooner than the batch dispatch.
            prev_finish = max(
                (ts for ts in finished_at[:idx] if ts is not None), default=None
            )
            slot_start = max(start_time, prev_finish) if prev_finish else start_time
            cutoff = slot_start + per_call_budget
            if now >= cutoff:
                placeholder = (
                    f"[DeepSeek failure] timed out after {per_call_budget:.0f}s "
                    f"(worker did not return — likely socket deadlock)"
                )
                log_warning(
                    f"call_deepseek_many: prompt {idx + 1}/{len(prompts)} timed out "
                    f"({per_call_budget:.0f}s); abandoning daemon worker"
                )
                results[idx] = placeholder
                finished_at[idx] = now
                with completed_lock:
                    completed[0] += 1
                    if completed[0] >= len(prompts):
                        completion.set()

    # Anything still pending after we leave the wait loop counts as a
    # timeout placeholder; daemon workers will keep running in the
    # background but cannot block process exit.
    for idx in range(len(prompts)):
        if results[idx] == "__PENDING__":
            placeholder = (
                f"[DeepSeek failure] abandoned after {per_call_budget:.0f}s wall clock"
            )
            log_warning(
                f"call_deepseek_many: prompt {idx + 1}/{len(prompts)} never returned; "
                "leaving daemon worker behind"
            )
            results[idx] = placeholder

    return results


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
