"""Offline checks: a Python child replaces the CLI, including on timeout."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from deepseek_robin_lite import codebuddy


SUCCESS = {"type": "result", "subtype": "success", "is_error": False, "result": "answer"}


@pytest.fixture
def cli(monkeypatch, tmp_path):
    popen = subprocess.Popen
    calls = []
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(codebuddy.shutil, "which", lambda name: sys.executable if name == "codebuddy" else None)

    def install(program):
        def run(args, **kwargs):
            assert args[0] == sys.executable
            assert not kwargs.get("shell")
            assert not list(Path(kwargs["cwd"]).iterdir())
            assert kwargs["env"]["HOME"] == str(tmp_path)
            system = Path(args[args.index("--system-prompt-file") + 1])
            if os.name == "posix":
                assert system.stat().st_mode & 0o777 == 0o600
            assert system.read_text(encoding="utf-8").startswith(("s", "private-role"))
            child = popen([sys.executable, "-I", "-c", program], **kwargs)
            calls.append((args, kwargs, child))
            return child

        monkeypatch.setattr(codebuddy.subprocess, "Popen", run)
        return calls

    return install


def test_available_never_runs_the_cli(cli, monkeypatch):
    calls = cli("raise AssertionError")
    assert codebuddy.available()
    monkeypatch.setattr(codebuddy.shutil, "which", lambda name: None)
    assert not codebuddy.available()
    with pytest.raises(codebuddy.CodeBuddyError, match="未安装"):
        codebuddy.complete("default", "system", "prompt", timeout=5)
    assert not calls


@pytest.mark.parametrize("model", ["default", "provider/kimi-k3"])
def test_cli_isolated_text_only_and_private(cli, monkeypatch, model):
    for name in ("CODEBUDDY_API_KEY", "OPENAI_API_KEY", "NODE_OPTIONS", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "do-not-inherit")
    calls = cli("""
import json, sys
payload = sys.stdin.buffer.read()
assert b"@" not in payload
data = json.loads(payload)
assert set(data) == {"prompt"}
print(json.dumps({
    "type": "result", "subtype": "success", "is_error": False,
    "result": data["prompt"],
    "usage": {"input_tokens": 8, "cache_read_input_tokens": 2, "cache_creation_input_tokens": 3,
              "output_tokens": 5},
}))
""")
    system, prompt = "private-role", "/command\n私有材料 @file"
    text, usage = codebuddy.complete(model, system, prompt, timeout=5)
    assert text == prompt
    assert usage == {"prompt_tokens": 13, "completion_tokens": 5, "total_tokens": 18}
    (args, kwargs, child), = calls
    assert child.returncode == 0 and not Path(kwargs["cwd"]).parent.exists()
    assert "do-not-inherit" not in kwargs["env"].values()
    assert all(s not in " ".join(args) for s in (system, "私有材料", "bypassPermissions"))
    assert {"-p", "--no-session-persistence", "--strict-mcp-config"} <= set(args)
    for flag, arg in (("--tools", ""), ("--permission-mode", "dontAsk"), ("--output-format", "json"),
                      ("--setting-sources", "project,local"), ("--max-turns", "1")):
        assert args[args.index(flag) + 1] == arg
    if model == "default":
        assert "--model" not in args
    else:
        assert args[args.index("--model") + 1] == model


@pytest.mark.parametrize("model", ["--tools", "../script", "m;whoami", "sk-" + "x" * 24, ""])
def test_invalid_model_cannot_start_cli(cli, model):
    calls = cli("raise AssertionError")
    with pytest.raises(codebuddy.CodeBuddyError, match="模型 ID"):
        codebuddy.complete(model, "s", "p", timeout=1)
    assert not calls


@pytest.mark.parametrize("changes", [
    {"is_error": True}, {"is_error": 0}, {"result": "  "}, {"result": ["partial"]},
    {"subtype": "error_max_turns"}, {"type": "assistant"}, {"errors": ["secret"]},
    {"permission_denials": ["secret"]}, {"terminal_reason": "aborted_streaming"},
    {"terminal_reason": "aborted_tools"}, {"stop_reason": "max_tokens"},
])
def test_only_accept_complete_success(changes):
    with pytest.raises(codebuddy.CodeBuddyError) as exc:
        codebuddy._result(0, json.dumps({**SUCCESS, **changes}).encode(), b"secret")
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize("out", [b"not JSON", b"[]", b"{}", b"\xff", b"{}\n{}"])
def test_reject_bad_json(out):
    with pytest.raises(codebuddy.CodeBuddyError):
        codebuddy._result(0, out, b"")


def test_cli_exit_code_and_auth_diagnostics_are_not_answers(cli):
    cli('import sys; print("Authentication required. Please use /login command. secret", file=sys.stderr)')
    with pytest.raises(codebuddy.CodeBuddyError, match="未登录") as exc:
        codebuddy.complete("default", "s", "p", timeout=5)
    assert "secret" not in str(exc.value)
    with pytest.raises(codebuddy.CodeBuddyError, match="未返回完整结果"):
        codebuddy._result(1, json.dumps(SUCCESS).encode(), b"failed")
    assert codebuddy._result(0, json.dumps(SUCCESS).encode(), b"") == ("answer", {})


@pytest.mark.parametrize("cancel", [True, False])
def test_stopped_child_is_reaped_and_tempdir_removed(cli, cancel):
    calls = cli("import time; time.sleep(30)")
    start = time.monotonic()
    with pytest.raises(codebuddy.CodeBuddyError, match="取消" if cancel else "超时"):
        codebuddy.complete("default", "s", "p", timeout=10 if cancel else 0.1,
                           cancelled=(lambda: bool(calls) and time.monotonic() - start > 0.05) if cancel else None)
    (_, kwargs, child), = calls
    assert child.returncode is not None and child.returncode != 0
    assert not Path(kwargs["cwd"]).parent.exists()
    assert time.monotonic() - start < 5


def test_precancelled_never_starts(cli):
    calls = cli("raise AssertionError")
    with pytest.raises(codebuddy.CodeBuddyError, match="取消"):
        codebuddy.complete("default", "s", "p", timeout=1, cancelled=lambda: True)
    assert not calls


def test_polling_preserves_large_stdin(cli):
    cli("""
import json, sys, time
time.sleep(0.3)
data = json.loads(sys.stdin.buffer.read())
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "result": str(len(data["prompt"]))}))
""")
    assert codebuddy.complete("default", "s", "x" * 200000, timeout=5, cancelled=lambda: False) == ("200000", {})
