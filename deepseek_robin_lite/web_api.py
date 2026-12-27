"""Same-origin API and static files for the single-user Robin web app."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import codebuddy, llm
from .connections import ApiConnection, CodeBuddyConnection, ModelConnection
from .conversations import ConversationStore
from .qoder import MODELS
from .runner import _cycle_dirs
from .utils import load_runs_index, read_run_id

_WEB = Path(__file__).resolve().parent / "web"
_STATIC = {"index.html", "app.js", "style.css", "robin.png", "vendor/lib.js", "vendor/LICENSES.txt"}
_LOOPBACK = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?")
_MAX_UPLOAD = 64 * 1024 * 1024
_MAX_FILES = 12
_PREVIEW = 512 * 1024
_SUFFIXES = {"evidence": {".txt", ".md", ".json", ".pdf", ".csv", ".tsv"}, "data": {".csv", ".tsv", ".fcs"}}
_PRIVATE = {"model-keys.json", "qoder_models_api_keys_for_codex.txt", "credentials.json", "api_keys.txt"}
_STAGES = {
    "data_analysis": "分析数据",
    "cross_cycle_reflection": "对照历轮结果",
    "research_framing": "梳理研究问题",
    "literature": "检索与核验文献",
    "mechanistic_map": "构建机制图谱",
    "round_1.candidates": "生成候选假设",
    "round_1.falcon_candidates": "检索候选证据",
    "round_1.candidate_ranking": "评估候选假设",
    "round_1.assays": "生成实验方案",
    "round_1.falcon_assays": "检索实验证据",
    "round_1.assay_ranking": "评估实验方案",
    "closed_loop": "整合实验反馈",
    "round_2.candidates": "更新候选假设",
    "round_2.falcon_candidates": "补充候选证据",
    "round_2.candidate_ranking": "重新评估候选假设",
    "round_2.assays": "更新实验方案",
    "round_2.falcon_assays": "补充实验证据",
    "round_2.assay_ranking": "重新评估实验方案",
    "experimental_recommendations": "整理实验建议",
    "summary": "撰写本轮摘要",
    "integrated_report": "撰写综合报告",
}
_REPORTS = {
    "ROBIN_LITE_FULL_REPORT.md": "综合报告",
    "experimental_recommendations.md": "实验建议",
    "cycle_{cycle}_summary.md": "本轮摘要",
    "literature_strategy/source_tier_audit.csv": "文献来源表",
    "literature_strategy/citation_audit/integrated_report.json": "报告引用审计",
    "ranked_therapeutic_candidates_experimental.csv": "反馈后候选排名",
    "ranked_therapeutic_candidates.csv": "候选排名",
    "rankings/candidate_pairwise_audit.json": "候选排名审计",
    "rankings/assay_pairwise_audit.json": "实验排名审计",
    "closed_loop/experimental_feedback_update.md": "实验反馈",
    "cross_cycle_reflection.md": "跨轮对照",
}


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class _Options(_Input):
    disease_name: str = Field("", max_length=300)
    candidate_generation_goal: str = Field("", max_length=10000)
    literature_email: str = Field("", max_length=254, pattern=r"^([^\s@]+@[^\s@]+)?$")
    output_label: str = Field("robin_agent", min_length=1, max_length=48, pattern=r"^[\p{L}\p{N}_ -]+$")
    literature_query_count: int = Field(5, ge=1, le=20)
    candidate_count: int = Field(8, ge=1, le=30)
    assay_count: int = Field(5, ge=1, le=15)
    ranking_pair_count: int = Field(20, ge=1, le=300)
    falcon_subqueries: int = Field(2, ge=0, le=10)
    falcon_per_subquery_top_k: int = Field(4, ge=1, le=10)
    round_2_enabled: bool = True
    use_fulltext_round2: bool = True
    validate_dois: bool = True
    language: Literal["简体中文", "English"] = "简体中文"
    max_tokens: int = Field(4096, ge=1500, le=8000)
    max_concurrent_requests: int = Field(2, ge=1, le=4)


class _Connection(_Input):
    kind: Literal["external", "workbuddy"] = "external"
    base_url: str = Field(max_length=1024)
    model: str = Field(max_length=160)
    api_key: str = Field(max_length=2048, repr=False)


class _CliConnection(_Input):
    kind: Literal["workbuddy_cli"]
    model: str = Field("default", max_length=160)


class _Send(_Input):
    id: str | None = None
    text: str = Field("", max_length=50000)
    model: str
    endpoint_id: str | None = Field(None, pattern="^[a-f0-9]{64}$")
    dry_run: bool
    mode: Literal["chat", "research", "retry"]
    options: _Options = Field(default_factory=_Options)
    kinds: list[Literal["evidence", "data"]] = Field(default_factory=list, max_length=_MAX_FILES)


class _Rename(_Input):
    title: str = Field(min_length=1, max_length=100)


class _Stop(_Input):
    turn: str = Field(min_length=1, max_length=64)


class _Import(_Input):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")


def _file(path: Path) -> bool:
    """Resolved roots and fixed relative names only; reject symlinks at any depth."""
    return path.is_file() and path.resolve() == path


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if _file(path) else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _run_path(base: Path, value: str) -> Path | None:
    path = Path(value)
    if path.parent == base and not path.name.startswith(".") and path.is_dir() and not path.is_symlink():
        return path
    return None


def _runs(base: Path) -> dict[str, dict]:
    if not _file(base / "runs_index.json"):
        return {}
    entries = load_runs_index(base)
    if not isinstance(entries, dict):
        return {}
    runs = {}
    for run_id, meta in entries.items():
        if not isinstance(meta, dict) or not isinstance(meta.get("run_dir"), str):
            continue
        try:
            path = _run_path(base, meta["run_dir"])
            if not path or not _file(path / "RUN_ID") or read_run_id(path) != run_id:
                continue
            # The index only advances on success. An interrupted cycle still exists on disk.
            cycles = _cycle_dirs(path)
            if cycles and _file(cycles[-1] / "status.json") and _file(cycles[-1] / "manifest.json"):
                runs[run_id] = {**meta, "last_cycle": len(cycles)}
        except (OSError, ValueError):
            continue
    return runs


def _cycles(base: Path, thread: dict) -> list[Path]:
    path = _run_path(base, thread.get("run_dir") or "")
    return _cycle_dirs(path) if path else []


def _progress(cycles: list[Path]) -> dict | None:
    if not cycles:
        return None
    latest = cycles[-1]
    config = _json(latest / "manifest.json").get("config")
    if not isinstance(config, dict):
        config = {}
    checkpoint = config.get("stage_checkpoint_filename")
    if not isinstance(checkpoint, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.json", checkpoint):
        checkpoint = "stage_done.json"
    prefix = latest.name + "."
    done = {k.removeprefix(prefix) for k in _json(latest.parent / checkpoint) if k.startswith(prefix)}
    complete = _json(latest / "status.json").get("status") == "completed"
    second = any(k.startswith("round_2.") for k in done) or (
        not complete and "summary" not in done and config.get("round_2_enabled")
        and config.get("closed_loop_update") and config.get("data_file_paths")
    )
    stages = [
        {"name": name, "done": complete or key in done} for key, name in _STAGES.items()
        if (len(cycles) > 1 or key != "cross_cycle_reflection") and (second or not key.startswith("round_2."))
    ]
    metrics = _json(latest.parent / "run_metrics.json")
    current = next((s["name"] for s in stages if not s["done"]), "已完成" if complete else "保存结果")
    return dict(cycle=len(cycles), done=sum(s["done"] for s in stages), total=len(stages), stage=current,
                stages=stages, tokens=metrics.get("total_tokens", 0), calls=metrics.get("calls", 0))


def _reports(cycles: list[Path]):
    for number, cycle in reversed(list(enumerate(cycles, 1))):
        if _json(cycle / "status.json").get("status") != "completed":
            continue
        for name, title in _REPORTS.items():
            path = cycle / name.format(cycle=number)
            if _file(path):
                yield path, dict(key=f"{number}-{path.name}", title=title, name=path.name,
                                 cycle=number, size=path.stat().st_size)


def _submit(store: ConversationStore, root: Path, payload: _Send, files: list[UploadFile],
            connection: ModelConnection | None = None) -> dict:
    if payload.endpoint_id is not None:
        if (not connection or connection.fingerprint != payload.endpoint_id or connection.model != payload.model):
            raise HTTPException(409, "接入已失效或已切换，请重新配置原接口和模型。")
    elif payload.model not in MODELS:
        raise HTTPException(400, "请选择可用的 Qoder 模型。")
    if len(files) != len(payload.kinds) or (payload.mode == "retry" and files):
        raise HTTPException(400, "附件用途与任务不匹配。")
    if sum(f.size or 0 for f in files) > _MAX_UPLOAD:
        raise HTTPException(413, "附件总大小不能超过 64 MiB。")
    directory = root / "uploads" / uuid4().hex
    attachments = []
    names = set()
    for file, kind in zip(files, payload.kinds):
        name = file.filename or ""
        ext = Path(name).suffix.lower()
        if (not name or name != name.strip() or re.search(r"[/\\:\x00-\x1f]", name)
                or name.startswith(".") or len(name.encode()) > 240 or name.casefold() in _PRIVATE
                or ext not in _SUFFIXES[kind] or (payload.mode == "chat" and ext == ".fcs")):
            raise HTTPException(400, "附件名称或格式不支持，请检查文件和用途。")
        if name.casefold() in names:
            raise HTTPException(400, "同一次上传的文件不能重名。")
        names.add(name.casefold())
        attachments.append(dict(name=name, kind=kind, path=str(directory / name)))
    if files:
        if directory.parent.is_symlink():
            raise HTTPException(400, "附件目录无效。")
        directory.mkdir(mode=0o700, parents=True)
    try:
        for source, attachment in zip(files, attachments):
            with Path(attachment["path"]).open("xb") as dest:
                shutil.copyfileobj(source.file, dest)
        thread = store.submit(payload.id, payload.text, payload.mode, payload.model, payload.dry_run,
                              attachments, payload.options.model_dump(), connection=connection)
        return {"id": thread["id"]}
    except Exception:
        if files:
            shutil.rmtree(directory, ignore_errors=True)
        raise


def _error(code: int, message: str) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=code)


def create_app(root: Path, output_base_dir: Path) -> FastAPI:
    root = root.expanduser()
    if root.is_symlink() or (root / "threads").is_symlink():
        raise ValueError("会话目录不支持符号链接。")
    root = root.resolve()
    base = output_base_dir.expanduser().resolve()
    store = ConversationStore(root, base)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    active: tuple[str, ModelConnection] | None = None
    connection_lock = Lock()
    generation = 0

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        headers = request.headers
        host = headers.get("host", "").lower()
        path = request.scope["path"]
        navigation = (request.method == "GET" and path == "/"
                      and headers.get("sec-fetch-mode") == "navigate")
        if (len(headers.getlist("host")) != 1 or not _LOOPBACK.fullmatch(host)
                or headers.getlist("origin") not in ([], [f"http://{host}"])
                or (not navigation and headers.get("sec-fetch-site") in {"cross-site", "same-site"})):
            return _error(403, "只允许本机同源请求。")
        if request.method not in {"GET", "HEAD"}:
            if headers.get("x-robin") != "1":
                return _error(403, "缺少本机请求标记。")
            # Browser FormData has a known length. Reject chunking before parsing any parts.
            size = headers.get("content-length", "0" if request.method == "DELETE" else "")
            if "transfer-encoding" in headers or not re.fullmatch(r"[0-9]{1,10}", size):
                return _error(411, "缺少有效的请求长度。")
            limit = _MAX_UPLOAD + 1024 * 1024 if path == "/api/send" else 4096
            if int(size) > limit:
                return _error(413, "请求过大，附件总大小不能超过 64 MiB。")
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        return response

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def invalid_input(request, exc):
        if isinstance(exc, ValidationError):
            for error in exc.errors(include_input=False):
                if error["loc"] == ("options", "output_label"):
                    return _error(422, "目录标签仅支持文字、数字、空格、下划线和连字符，最多 48 字。")
        return _error(422, "请检查提交的内容、附件和参数范围。")

    @app.exception_handler(KeyError)
    async def not_found(request, exc):
        return _error(404, "会话或研究记录不存在。")

    @app.exception_handler(OSError)
    @app.exception_handler(ValueError)
    @app.exception_handler(RuntimeError)
    async def rejected(request, exc):
        if isinstance(exc, OSError):
            return _error(500, "无法访问本地文件，请检查目录和磁盘空间。")
        # Only the store's own user-facing errors are suitable for the browser.
        message = str(exc) if re.fullmatch(r"[\u4e00-\u9fff，。、]+", str(exc)) else "无法处理请求，请检查本地记录和参数。"
        return _error(409 if isinstance(exc, RuntimeError) else 400, message)

    @app.get("/")
    def index():
        return static("index.html")

    @app.get("/static/{asset:path}")
    def static(asset: str):
        if asset not in _STATIC or not _file(_WEB / asset):
            raise HTTPException(404, "文件不存在。")
        return FileResponse(_WEB / asset)

    @app.get("/api/health")
    def health():
        try:
            response = httpx.get("http://127.0.0.1:8788/health", timeout=1, trust_env=False)
            online = response.status_code == 200
        except httpx.HTTPError:
            online = False
        return {"online": online, "codebuddy": codebuddy.available()}

    @app.get("/api/connection")
    def connection_info():
        current = active
        if not current:
            return {}
        kind, connection = current
        return dict(kind=kind, model=connection.model,
                    base_url=connection.base_url if isinstance(connection, ApiConnection) else "",
                    endpoint_id=connection.fingerprint)

    @app.post("/api/connection")
    def connect(data: _Connection | _CliConnection):
        nonlocal active, generation
        try:
            connection = (CodeBuddyConnection(data.model) if isinstance(data, _CliConnection)
                          else ApiConnection(data.base_url, data.model, data.api_key))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        previous = generation
        if store.busy():
            raise HTTPException(409, "请等当前任务完成后再更换接入。")
        try:
            llm.test_connection(connection)
        except codebuddy.CodeBuddyError as exc:
            raise HTTPException(502, str(exc)) from None
        except llm._CallFailed as exc:
            status = re.search(r"HTTP [0-9]{3}\b", str(exc))
            reason = f"（{status.group()}）" if status else ""
            raise HTTPException(502, f"测试失败{reason}，请检查地址、模型和 API Key。") from None
        # Do not overwrite a newer selection if two tabs tested different keys.
        with connection_lock:
            if generation != previous or store.busy():
                raise HTTPException(409, "模型接入或任务状态已变化，请重试。")
            active = data.kind, connection
            generation += 1
            return connection_info()

    @app.delete("/api/connection")
    def clear_connection():
        nonlocal active, generation
        with connection_lock:
            if store.busy():
                raise HTTPException(409, "请等当前任务完成后再清除接入。")
            active = None
            generation += 1
        return {}

    @app.get("/api/state")
    def state():
        runs = sorted(_runs(base).items(), key=lambda pair: str(pair[1].get("last_updated", "")), reverse=True)
        return {
            "threads": store.list_threads(), "busy": store.busy(), "models": list(MODELS),
            "runs": [dict(id=k, title=v.get("question_goal") or v.get("label") or k,
                          cycle=v.get("last_cycle", 0)) for k, v in runs],
            "output_base_dir": str(base),
        }

    @app.get("/api/threads/{thread_id}")
    def thread(thread_id: str):
        record = store.view(thread_id)
        cycles = _cycles(base, record)
        return {**record, "progress": _progress(cycles), "files": [info for _, info in _reports(cycles)]}

    def submit(payload, files):
        if not payload.endpoint_id:
            return _submit(store, root, payload, files)
        # Make selecting a credential and starting the task atomic with respect to clearing it.
        with connection_lock:
            return _submit(store, root, payload, files, active[1] if active else None)

    @app.post("/api/send")
    async def send(request: Request):
        if request.headers.get("content-type", "").partition(";")[0].lower() != "multipart/form-data":
            raise HTTPException(415, "请使用表单提交消息。")
        async with request.form(max_files=_MAX_FILES, max_fields=1, max_part_size=_PREVIEW) as form:
            files = form.getlist("files")
            payload = form.get("payload")
            if (not isinstance(payload, str) or len(form.getlist("payload")) != 1 or form.keys() - {"payload", "files"}
                    or not all(isinstance(f, UploadFile) for f in files)):
                raise HTTPException(400, "提交格式无效。")
            return await run_in_threadpool(submit, _Send.model_validate_json(payload), files)

    @app.post("/api/threads/{thread_id}/stop")
    def stop(thread_id: str, data: _Stop):
        store.stop_chat(thread_id, data.turn)
        return {"id": thread_id}

    @app.post("/api/threads/{thread_id}/rename")
    def rename(thread_id: str, data: _Rename):
        store.rename(thread_id, data.title)
        return {"id": thread_id}

    @app.delete("/api/threads/{thread_id}")
    def delete(thread_id: str):
        store.delete(thread_id)
        return {"id": thread_id}

    @app.post("/api/import")
    def import_run(data: _Import):
        run = _runs(base).get(data.id)
        if not run:
            raise HTTPException(404, "未找到本地研究记录。")
        return {"id": store.import_run(Path(run["run_dir"]))["id"]}

    @app.get("/api/threads/{thread_id}/files/{key}")
    def file(thread_id: str, key: str, download: bool = False):
        for path, info in _reports(_cycles(base, store.get(thread_id))):
            if info["key"] != key:
                continue
            if download:
                return FileResponse(path, media_type="application/octet-stream", filename=path.name)
            with path.open("rb") as stream:
                content = stream.read(_PREVIEW + 1)
            headers = {"X-Robin-Truncated": "1"} if len(content) > _PREVIEW else {}
            return PlainTextResponse(content[:_PREVIEW].decode(errors="replace"), headers=headers)
        raise HTTPException(404, "文件不存在或研究尚未完成。")

    return app
