"""One text-only request through a locally authenticated WorkBuddy Code CLI."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import suppress
from pathlib import Path

from deepseek_robin_lite.connections import validate_model


class CodeBuddyError(RuntimeError):
    """A message safe to show without exposing CLI diagnostics."""


def available() -> bool:
    """Check installation only. Authentication belongs to the CLI."""
    return shutil.which("codebuddy") is not None


def _command() -> list[str]:
    binary = shutil.which("codebuddy")
    if not binary:
        raise CodeBuddyError("未安装 WorkBuddy Code，或在 PATH 中找不到 codebuddy。")
    binary = os.path.abspath(binary)
    if os.name != "nt" or binary.lower().endswith(".exe"):
        return [binary]
    # Windows can run .cmd under a shell even with shell=False. Invoke npm's JS entry directly.
    node = shutil.which("node.exe")
    folder = Path(binary).parent
    modules = folder.parent if folder.name == ".bin" else folder / "node_modules"
    entry = modules / "@tencent-ai/codebuddy-code/bin/codebuddy"
    if node and entry.is_file():
        return [os.path.abspath(node), str(entry)]
    raise CodeBuddyError("请检查 WorkBuddy Code 与 Node.js 的安装。")


def _usage(usage: object) -> dict[str, int]:
    if not isinstance(usage, dict):
        return {}
    prompt = usage.get("input_tokens")
    completion = usage.get("output_tokens")
    read = usage.get("cache_read_input_tokens") or 0
    written = usage.get("cache_creation_input_tokens") or 0
    if not all(type(n) is int and n >= 0 for n in (prompt, completion, read, written)):
        return {}
    prompt += read + written
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}


def _result(code: int, out: bytes, err: bytes) -> tuple[str, dict[str, int]]:
    try:
        data = json.loads(out.decode("utf-8"))
    except (ValueError, RecursionError):
        data = None
    # The CLI can return success and partial text even after an interruption.
    if (code == 0 and isinstance(data, dict) and data.get("type") == "result"
            and data.get("subtype") == "success" and data.get("is_error") is False
            and not data.get("errors") and not data.get("error") and not data.get("errors_info")
            and not data.get("permission_denials") and data.get("terminal_reason") is None
            and data.get("stop_reason") in (None, "end_turn", "stop", "stop_sequence")
            and isinstance(data.get("result"), str) and data["result"].strip()):
        return data["result"], _usage(data.get("usage"))

    if isinstance(data, dict) and data.get("terminal_reason") in ("aborted_tools", "aborted_streaming"):
        raise CodeBuddyError("WorkBuddy Code 请求已取消。")
    # CLI 2.192.0 exits 0 with empty stdout and an authentication error on stderr.
    diagnostic = (out + b"\n" + err).decode("utf-8", "replace")
    if re.search(r"(?i)\b401\b|unauthori[sz]ed|unauthenticated|not logged in|"
                 r"\b(?:log ?in|sign ?in|authentication)\b|invalid api key|登录", diagnostic):
        raise CodeBuddyError("WorkBuddy Code 未登录或登录已过期，请在本机终端运行 codebuddy 后输入 /login。")
    raise CodeBuddyError("WorkBuddy Code 未返回完整结果，请检查本机 CLI 版本、模型和网络。")


def _communicate(
    proc: subprocess.Popen, payload: bytes, deadline: float, cancelled: Callable[[], bool] | None,
) -> tuple[bytes, bytes]:
    # Calling communicate() again after a timeout can strand a partly written
    # research prompt in the pipe. Let one worker own the whole exchange.
    with ThreadPoolExecutor(max_workers=1) as worker:
        try:
            result = worker.submit(proc.communicate, payload)
            while True:
                if cancelled and cancelled():
                    raise CodeBuddyError("WorkBuddy Code 请求已取消。")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CodeBuddyError("WorkBuddy Code 请求超时。")
                done, _ = wait([result], timeout=min(remaining, 0.2) if cancelled else remaining)
                if done:
                    return result.result()
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                proc.wait()


def complete(
    model: str, system: str, prompt: str, *, timeout: float, cancelled: Callable[[], bool] | None = None,
) -> tuple[str, dict[str, int]]:
    try:
        model = validate_model(model)
    except ValueError:
        raise CodeBuddyError("请检查 WorkBuddy Code 模型 ID。") from None
    if cancelled and cancelled():
        raise CodeBuddyError("WorkBuddy Code 请求已取消。")
    if not math.isfinite(timeout) or timeout <= 0:
        raise CodeBuddyError("WorkBuddy Code 请求超时。")
    args = [
        *_command(), "-p", "--output-format", "json", "--max-turns", "1",
        "--tools", "", "--strict-mcp-config", "--permission-mode", "dontAsk",
        "--setting-sources", "project,local", "--no-session-persistence",
    ]
    if model != "default":
        args.extend(["--model", model])
    # Don't let a leading slash or @filename be interpreted as CLI input syntax.
    payload = json.dumps({"prompt": prompt}, ensure_ascii=False).replace("@", r"\u0040").encode("utf-8")
    names = ("PATH", "HOME", "LANG")
    if os.name == "nt":
        names += ("USERPROFILE", "SYSTEMROOT", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP")
    env = {key: os.environ[key] for key in names if key in os.environ}
    deadline = time.monotonic() + timeout
    try:
        with tempfile.TemporaryDirectory(prefix="robin-codebuddy-") as folder:
            cwd = Path(folder, "work")
            cwd.mkdir(mode=0o700)
            # Preserve the system role without publishing private data in argv.
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=folder, delete=False) as instructions:
                instructions.write(system)
                instructions.write('\n\nAnswer the "prompt" field in the user JSON. Do not use tools.')
                args.extend(["--system-prompt-file", instructions.name])
            with subprocess.Popen(
                args, cwd=cwd, env=env, start_new_session=os.name == "posix",
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            ) as proc:
                out, err = _communicate(proc, payload, deadline, cancelled)
    except OSError:
        raise CodeBuddyError("无法运行 WorkBuddy Code，请检查本机 CLI 安装和权限。") from None
    return _result(proc.returncode, out, err)
