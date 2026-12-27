"""Use isolated files, the offline pipeline and a stub Qoder transport only."""

import json
import threading
import time
from contextlib import nullcontext
from pathlib import Path

import pytest

from deepseek_robin_lite import llm, runner
from deepseek_robin_lite.conversations import ConversationStore


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QODER_HOME", str(tmp_path / "absent"))
    return ConversationStore(tmp_path / "agent", tmp_path / "runs")


def attach(store, filename, content, kind="evidence"):
    path = store.root / "uploads" / "batch" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return dict(path=str(path), name=filename, kind=kind)


def send(store, thread_id=None, *, text="Review research quality", mode="chat", dry_run=True,
         model="kimi", attachments=None):
    options = dict(candidate_count=2, assay_count=2, literature_query_count=1,
                   ranking_pair_count=1, falcon_subqueries=0, max_tokens=2048)
    return store.submit(thread_id, text, mode, model, dry_run, attachments or [], options)


def done(store, item):
    deadline = time.monotonic() + 15
    while store.busy():
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return store.get(item["id"])


def test_chat_lifecycle_and_interruption(store, monkeypatch):
    monkeypatch.setattr(llm, "make_client", lambda *_: pytest.fail("dry chat should be offline"))
    thread = done(store, send(store))
    assert thread["status"] == "completed"
    assert "离线演练" in thread["messages"][-1]["content"]
    tid = thread["id"]
    store.rename(tid, "Review")
    other = done(store, send(store))
    first, second = store.list_threads()
    assert first["id"] == other["id"] and second["title"] == "Review"
    assert "messages" not in first
    with pytest.raises(KeyError):
        store.delete("../")
    store.delete(other["id"])
    with pytest.raises(KeyError):
        store.get(other["id"])
    path = store.root / "threads" / tid / "thread.json"
    interrupted = store.get(tid)
    interrupted.update(status="running", messages=interrupted["messages"][:1])
    path.write_text(json.dumps(interrupted))
    reloaded = ConversationStore(store.root, store.output_base_dir)
    assert reloaded.get(tid)["status"] == "failed"
    assert "中断" in reloaded.get(tid)["error"]
    assert not reloaded.busy()


def test_bounded_context_exclusive_worker_and_metrics(store, tmp_path, monkeypatch):
    entered, resume = threading.Event(), threading.Event()
    prompts = []

    def fake_call(client, settings, prompt, *, system_prompt, on_delta, cancelled):
        assert not settings.cache_enabled and system_prompt
        prompts.append(json.loads(prompt))
        on_delta("do")
        assert not cancelled()
        entered.set()
        assert resume.wait(5)
        llm._record("calls")
        return "done"

    monkeypatch.setattr(llm, "make_client", lambda settings: nullcontext())
    monkeypatch.setattr(llm, "call_deepseek", fake_call)
    previous = tmp_path / "previous" / "run_metrics.json"
    llm.reset_metrics(previous)
    original = previous.read_bytes()
    demo = done(store, send(store, text="unshared demo"))
    files = [attach(store, "notes.txt", "x" * 20000), attach(store, "data.csv", "a,b\n2,3", "data")]
    item = send(store, demo["id"], text="first", dry_run=False, attachments=files)
    try:
        assert item["status"] == "running" and entered.wait(5)
        assert store.view(item["id"])["partial"] == "do"
        assert "partial" not in store.list_threads()[0]
        with pytest.raises(RuntimeError):
            send(store)
        with pytest.raises(RuntimeError):
            store.delete(item["id"])
        store.rename(item["id"], "Changed while working")
    finally:
        resume.set()
    result = done(store, item)
    assert "partial" not in store.view(item["id"])
    assert result["title"] == "Changed while working"
    assert result["status"] == "completed"
    assert "unshared demo" not in str(prompts)
    notes, table = prompts[0]["attachments"]
    assert len(notes["excerpt"]) == 4000 and "2,3" in table["excerpt"]
    assert str(tmp_path) not in str(prompts) + str(result)
    done(store, send(store, item["id"], text="follow-up", dry_run=False))
    assert [m["content"] for m in prompts[-1]["history"]] == ["first", "done"]
    assert previous.read_bytes() == original


def test_stop_discards_incomplete_chat_and_resets_before_next_turn(store, monkeypatch):
    entered, resume = threading.Event(), threading.Event()

    def interrupted(client, settings, prompt, *, on_delta, cancelled, **kwargs):
        on_delta("not a final answer")
        entered.set()
        assert resume.wait(5) and cancelled()
        raise llm.ChatCancelled()

    monkeypatch.setattr(llm, "make_client", lambda settings: nullcontext())
    monkeypatch.setattr(llm, "call_deepseek", interrupted)
    item = send(store, dry_run=False)
    tid = item["id"]
    try:
        assert entered.wait(5)
        with pytest.raises(RuntimeError):
            store.stop_chat(tid, "stale")
        assert not store.view(tid)["cancelling"]
        store.stop_chat(tid, item["messages"][-1]["created_at"])
        assert store.view(tid)["cancelling"]
        store.rename(tid, "cancelled")
    finally:
        resume.set()
    stopped = done(store, item)
    assert "not a final answer" not in str(stopped)
    assert stopped["messages"][-1]["cancelled"] is True

    def check(client, settings, prompt, *, cancelled, **kwargs):
        assert json.loads(prompt)["history"] == [] and not cancelled()
        return "new answer"

    monkeypatch.setattr(llm, "call_deepseek", check)
    result = done(store, send(store, tid, text="again", dry_run=False))
    assert result["messages"][-1]["content"] == "new answer"


def test_input_and_failure_privacy(store, monkeypatch):
    with pytest.raises(ValueError):
        send(store, attachments=[attach(store, "model-keys.json", "dummy")])
    with pytest.raises(ValueError):
        send(store, attachments=[dict(path="/etc/hosts", name="hosts", kind="evidence")])
    with pytest.raises(ValueError):
        store.submit(None, "test", "research", "kimi", True, [], {"data_file_paths": ["/etc/hosts"]})

    def fail(*args, **kwargs):
        raise RuntimeError("private note or credential")

    monkeypatch.setattr(llm, "make_client", fail)
    item = done(store, send(store, dry_run=False))
    assert item["status"] == "failed" and item["error"]
    assert "private note" not in str(item)
    assert not runner._RUN_LOCK.locked()


def test_offline_research_retry_follow_up_cycle_and_import(store, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("private study data")

    with monkeypatch.context() as patch:
        patch.setattr(runner, "_run_one_cycle", fail)
        item = done(store, send(store, mode="research", attachments=[attach(store, "notes.md", "study")]))
    assert item["status"] == item["research_status"] == "failed"
    assert item["cycle"] == 1 and item["research_model"] == "kimi"
    assert "private study data" not in str(item)
    tid = item["id"]
    run_dir = Path(item["run_dir"])
    chat = done(store, send(store, tid, text="Why?", model="glm"))
    assert chat["status"] == "completed" and chat["research_status"] == "failed"
    for changes in ({"model": "glm"}, {"dry_run": False}):
        with pytest.raises(ValueError):
            send(store, tid, mode="retry", **changes)
    resumed = done(store, send(store, tid, mode="retry", text=""))
    assert resumed["status"] == "completed" and resumed["cycle"] == 1
    assert "离线演练" in resumed["messages"][-1]["content"]
    with pytest.raises(ValueError, match="新建会话"):
        send(store, tid, mode="research")
    with pytest.raises(ValueError, match="重试"):
        send(store, tid, mode="retry")
    data = attach(store, "new.csv", "a,b\n2,3\n3,5\n", "data")
    second = done(store, send(store, tid, text="Compare", mode="research", model="glm", attachments=[data]))
    assert second["cycle"] == 2 and second["status"] == "completed"
    manifest = json.loads((run_dir / "cycle_2/manifest.json").read_text())
    assert manifest["config"]["experimental_result_goal"] == "Compare"
    assert manifest["settings"]["model"] == "gmodel"
    assert store.import_run(run_dir)["id"] == tid
    store.delete(tid)
    assert (run_dir / "cycle_2/ROBIN_LITE_FULL_REPORT.md").is_file()
    restored = store.import_run(run_dir)
    assert restored["model"] == "glm" and restored["cycle"] == 2
    assert restored["id"] != tid
    with pytest.raises(ValueError):
        store.import_run(store.root)


def test_import_and_chat_report_context_respect_run_boundary(store, tmp_path, monkeypatch):
    original = done(store, send(store, mode="research"))
    run_dir = Path(original["run_dir"])
    cycle = run_dir / "cycle_1"
    store.delete(original["id"])
    # Model-call behavior is stubbed; no paid requests or external research.
    status_path, manifest_path = cycle / "status.json", cycle / "manifest.json"
    state, manifest = json.loads(status_path.read_text()), json.loads(manifest_path.read_text())
    state["dry_run"] = manifest["settings"]["dry_run"] = False
    status_path.write_text(json.dumps(state))
    manifest_path.write_text(json.dumps(manifest))
    report = cycle / "ROBIN_LITE_FULL_REPORT.md"
    report.write_text("result:" + "x" * 9000 + "omitted")
    imported = store.import_run(run_dir)
    assert "result:" in imported["messages"][-1]["content"]
    prompts = []

    def respond(client, settings, prompt, **kwargs):
        prompts.append(json.loads(prompt))
        return "ok"

    monkeypatch.setattr(llm, "make_client", lambda settings: nullcontext())
    monkeypatch.setattr(llm, "call_deepseek", respond)
    done(store, send(store, imported["id"], dry_run=False))
    assert prompts[-1]["report_excerpt"].startswith("result:")
    assert "omitted" not in str(prompts)
    private = tmp_path / "private.txt"
    private.write_text("not an input")
    report.unlink()
    report.symlink_to(private)
    done(store, send(store, imported["id"], dry_run=False))
    assert not prompts[-1]["report_excerpt"] and "not an input" not in str(prompts)
    store.delete(imported["id"])
    manifest_path.unlink()
    manifest_path.symlink_to(private)
    with pytest.raises(ValueError, match="清单"):
        store.import_run(run_dir)
