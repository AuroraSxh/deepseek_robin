"""v2.1.4: lightweight global logger so silently-swallowed exceptions leave a trail.

Pre-v2.1.4 we widened every ``except RuntimeError`` to ``except Exception`` and added
several BaseException safety nets. That made the pipeline resilient — but also
*silent*: when something failed (e.g. ThreadPoolExecutor death-locking on Windows
+ SOCKS), no traceback was written anywhere, so the user could only guess.

This module gives the codebase one place to:

* Bind the active run's debug directory once (``attach_run_dir``).
* Log informational progress messages (``log_info``).
* Log full tracebacks for *any* exception ever caught (``log_exception``).

The log file lives at ``<run_dir>/debug/robin.log``. It is *additive* — we never
overwrite, so resumed cycles keep their history. Every line is also mirrored to
stderr so users running interactively still see what happened.

Nothing here ever raises: the logger is a diagnostic aid, not a critical path.
"""

from __future__ import annotations

import datetime
import sys
import threading
import traceback
from pathlib import Path

_lock = threading.Lock()
_run_dir: Path | None = None
_log_path: Path | None = None
_session_id: str = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


def _safe_write(line: str) -> None:
    """Append a single line to the debug log; never raises."""
    if _log_path is None:
        return
    try:
        _log_path.parent.mkdir(parents=True, exist_ok=True)
        with _log_path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            if not line.endswith("\n"):
                handle.write("\n")
    except Exception:
        # Logging must never bring down the pipeline.
        pass


def attach_run_dir(run_dir: Path | str) -> Path:
    """Point the global logger at ``<run_dir>/debug/robin.log`` for the rest of the run.

    Returns the resolved log file path so callers can mention it in user-facing
    messages (e.g. cycle_failed.txt). Safe to call multiple times — the latest
    call wins, which is what we want when resuming into a different run_dir.
    """
    global _run_dir, _log_path
    with _lock:
        _run_dir = Path(run_dir)
        _log_path = _run_dir / "debug" / "robin.log"
        try:
            _log_path.parent.mkdir(parents=True, exist_ok=True)
            header = (
                f"\n=== Robin debug log session {_session_id} attached to {_run_dir} ===\n"
                f"  Python: {sys.version.split()[0]} | platform: {sys.platform}\n"
            )
            with _log_path.open("a", encoding="utf-8") as handle:
                handle.write(header)
        except Exception:
            pass
    return _log_path


def get_log_path() -> Path | None:
    return _log_path


def _timestamp() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log_info(message: str, *, echo: bool = False) -> None:
    """Log a one-liner. ``echo=True`` also writes to stderr."""
    line = f"[{_timestamp()}] INFO  {message}"
    _safe_write(line)
    if echo:
        try:
            print(line, file=sys.stderr, flush=True)
        except Exception:
            pass


def log_warning(message: str, *, echo: bool = True) -> None:
    line = f"[{_timestamp()}] WARN  {message}"
    _safe_write(line)
    if echo:
        try:
            print(line, file=sys.stderr, flush=True)
        except Exception:
            pass


def log_exception(
    context: str,
    exc: BaseException,
    *,
    echo: bool = True,
) -> None:
    """Record ``exc`` with a full traceback under the given ``context`` label.

    Use at every ``except`` site: even when the higher-level code writes a
    placeholder and keeps going, the traceback ends up in robin.log so the
    user has something to read when the diagnosis is "the pipeline kept
    running but produced nothing useful".
    """
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    line = (
        f"[{_timestamp()}] ERROR {context}\n"
        f"  type: {type(exc).__name__}\n"
        f"  message: {exc}\n"
        f"--- traceback ---\n{tb}--- end traceback ---"
    )
    _safe_write(line)
    if echo:
        try:
            short = f"[{_timestamp()}] ERROR {context}: {type(exc).__name__}: {exc}"
            print(short, file=sys.stderr, flush=True)
        except Exception:
            pass
