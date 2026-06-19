"""Utility helpers for DeepSeek Robin-lite."""

from __future__ import annotations

import os
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Iterable


def configure_deepseek_network() -> None:
    """Avoid local proxy settings breaking DeepSeek TLS requests."""

    no_proxy_hosts = "localhost,127.0.0.1,::1,api.deepseek.com,.deepseek.com"
    os.environ["NO_PROXY"] = no_proxy_hosts
    os.environ["no_proxy"] = no_proxy_hosts


def load_dotenv_if_available(path: str | Path = ".env") -> None:
    """Load simple KEY=VALUE lines without requiring python-dotenv."""

    env_path = Path(path)
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def read_supplemental_files(file_paths: Iterable[str]) -> str:
    """Read user-specified absolute-path context files into one text block."""

    chunks: list[str] = []
    for file_path in file_paths:
        if not file_path or not file_path.strip():
            continue
        path = Path(file_path).expanduser()
        if not path.is_absolute():
            raise ValueError(f"Supplemental file path must be absolute: {file_path}")
        if not path.exists():
            raise FileNotFoundError(f"Supplemental file does not exist: {path}")
        if not path.is_file():
            raise ValueError(f"Supplemental path is not a file: {path}")
        text = path.read_text(encoding="utf-8", errors="replace")
        chunks.append(f"\n\n--- File: {path} ---\n{text}")
    return "".join(chunks)


def safe_label(label: str) -> str:
    cleaned = "".join(c if c.isalnum() or c in "._-" else "_" for c in label.strip())
    return cleaned or "deepseek_robin_lite"


def make_run_dir(output_label: str, base_dir: str | Path = "robin_output") -> Path:
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    run_dir = Path(base_dir) / f"{safe_label(output_label)}_{timestamp}"
    run_dir.mkdir(parents=True, exist_ok=False)
    for child in [
        "prompts",
        "literature_strategy",
        "analyses",
        "candidate_hypotheses",
        "assay_hypotheses",
        "rankings",
    ]:
        (run_dir / child).mkdir()

    # v2.1.1: 生成 RUN_ID，写盘 + 注册到索引
    run_id = generate_run_id(output_label)
    (run_dir / "RUN_ID").write_text(run_id + "\n", encoding="utf-8")
    update_runs_index(
        base_dir,
        run_id,
        label=output_label,
        run_dir=run_dir,
        last_cycle=0,  # 还没跑任何 cycle
    )
    return run_dir


def write_text(path: str | Path, text: str) -> None:
    """写文件，跨平台稳：自动 mkdir parents，Windows 上自动绕过 MAX_PATH=260 限制。

    Windows 默认 ``MAX_PATH=260`` 字符；超过会 FileNotFoundError。
    我们在 Windows 上把绝对路径加 ``\\\\?\\`` 前缀（NT 内核长路径模式），
    这样不依赖注册表 ``LongPathsEnabled`` 也能写出 ~32K 字符的路径。
    """

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # Windows 长路径绕过
        abs_str = str(p.resolve())
        if len(abs_str) >= 240 and not abs_str.startswith("\\\\?\\"):
            # UNC 路径不同写法，但 robin_output 都是本地路径，简单加前缀即可
            abs_str = "\\\\?\\" + abs_str
        with open(abs_str, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return
    p.write_text(text, encoding="utf-8")


def read_cached(path: str | Path, resume_existing: bool) -> str | None:
    file_path = Path(path)
    if resume_existing and file_path.exists() and file_path.stat().st_size > 0:
        return file_path.read_text(encoding="utf-8")
    return None


def extract_json_payload(text: str) -> object:
    """Parse JSON, tolerating fenced code blocks, prose, and truncation.

    Falls back to ``json_repair`` so callers can recover from responses that
    hit ``max_tokens`` mid-string. Raises ``ValueError`` only if every fallback
    path fails.
    """

    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    object_start = stripped.find("{")
    object_end = stripped.rfind("}")
    array_start = stripped.find("[")
    array_end = stripped.rfind("]")
    candidates = []
    if object_start != -1 and object_end > object_start:
        candidates.append(stripped[object_start : object_end + 1])
    if array_start != -1 and array_end > array_start:
        candidates.append(stripped[array_start : array_end + 1])
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue

    # Last-resort: json_repair handles truncated strings and missing closing
    # brackets (common when DeepSeek hits max_tokens mid-array).
    try:
        from json_repair import repair_json  # type: ignore[import-not-found]
    except ImportError:
        raise ValueError(f"No valid JSON payload found in response: {text[:500]}")
    try:
        repaired = repair_json(stripped, return_objects=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"json_repair failed on response: {exc}") from exc
    if repaired in (None, "", {}, []):
        raise ValueError(f"No valid JSON payload found in response: {text[:500]}")
    return repaired


def slugify(value: str, fallback: str = "item", *, max_length: int = 40) -> str:
    """生成文件/目录安全 slug。

    v2.1.2: 默认从 80 → 40 缩短，缓解 Windows MAX_PATH=260 限制下的长路径问题。
    在 candidate 名特别长时（80+ 字符），原来 ``candidate_NN_<slug>_evidence.md`` 容易超 260。
    """
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("_")
    return slug[:max_length] or fallback


# ---------------------------------------------------------------------------
# Run ID + cross-run index (v2.1.1)
# ---------------------------------------------------------------------------

# Base32 字母表去掉易混 0/O/1/I/L
_BASE32_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _label_slug_for_id(label: str, max_chars: int = 12) -> str:
    """提取 label 里的字母数字，做为 ID 前缀。"""
    s = re.sub(r"[^A-Za-z0-9]+", "", label).lower()
    return s[:max_chars] or "run"


def generate_run_id(label: str, *, suffix_len: int = 6) -> str:
    """生成短可记忆 ID: ``<label-slug>-<6-char-base32>``。

    例: ``dryamd-K9Q2X8``、``mash-P3RT7B``。
    32^6 ≈ 10亿 几乎不撞；几个字符易复制；前缀让你一眼看出项目。
    """

    import secrets

    suffix = "".join(secrets.choice(_BASE32_ALPHABET) for _ in range(suffix_len))
    return f"{_label_slug_for_id(label)}-{suffix}"


def load_runs_index(output_base_dir: str | Path) -> dict[str, dict]:
    """读取 ``<output_base>/runs_index.json``（如果存在）。"""
    path = Path(output_base_dir) / "runs_index.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def update_runs_index(
    output_base_dir: str | Path,
    run_id: str,
    *,
    label: str | None = None,
    disease_name: str | None = None,
    question_goal: str | None = None,
    run_dir: str | Path | None = None,
    last_cycle: int | None = None,
) -> None:
    """新增或更新 runs_index.json 里的一条记录。"""
    index = load_runs_index(output_base_dir)
    entry = index.get(run_id, {})
    if label is not None:
        entry["label"] = label
    if disease_name is not None:
        entry["disease_name"] = disease_name
    if question_goal is not None:
        entry["question_goal"] = question_goal
    if run_dir is not None:
        entry["run_dir"] = str(run_dir)
    if last_cycle is not None:
        entry["last_cycle"] = int(last_cycle)
    entry["last_updated"] = datetime.now().isoformat(timespec="seconds")
    if "created_at" not in entry:
        entry["created_at"] = entry["last_updated"]
    index[run_id] = entry
    out_path = Path(output_base_dir) / "runs_index.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(index, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )


def resolve_run_dir_or_id(
    id_or_path: str,
    output_base_dir: str | Path = "robin_output",
) -> Path:
    """``id_or_path`` 既可以是路径也可以是 run_id。

    解析顺序：
    1. 如果是已存在的目录路径 → 直接返回 resolved 路径
    2. 查 ``<output_base>/runs_index.json``，找到对应的 run_dir
    3. 遍历 ``<output_base>/*/RUN_ID`` 文件，匹配内容
    4. 找不到则 ``SystemExit``
    """

    p = Path(id_or_path)
    if p.is_dir():
        return p.resolve()

    base = Path(output_base_dir).expanduser()
    if base.exists():
        index = load_runs_index(base)
        if id_or_path in index:
            run_dir_str = index[id_or_path].get("run_dir")
            if run_dir_str and Path(run_dir_str).exists():
                return Path(run_dir_str).resolve()

        for run_id_file in base.glob("*/RUN_ID"):
            try:
                if run_id_file.read_text(encoding="utf-8").strip() == id_or_path:
                    return run_id_file.parent.resolve()
            except OSError:
                continue

    raise SystemExit(
        f"找不到 run_id 或路径: '{id_or_path}'\n"
        f"  - 不是已存在的目录\n"
        f"  - 不在 {base / 'runs_index.json'} 索引里\n"
        f"  - 在 {base}/*/RUN_ID 里也没匹配到\n"
        f"用 `python -m deepseek_robin_lite.cli list-runs --output-base-dir {base}` 查看所有 runs。"
    )


def read_run_id(run_dir: str | Path) -> str | None:
    """从 ``run_dir/RUN_ID`` 读取 run_id；不存在返回 None。"""
    path = Path(run_dir) / "RUN_ID"
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8").strip() or None


def parse_jsonl_items(text: str, *, item_key: str | None = None) -> list[dict]:
    """Parse a JSONL response (one JSON object per line) with truncation safety.

    Strategy:
    1. Strip ```jsonl fences if present.
    2. For each non-empty line, ``json.loads`` it; if parsing fails, try
       ``json_repair`` as a salvage; if still fails, skip that line.
    3. If the text was emitted as a single big JSON array (legacy format),
       fall back to ``extract_json_payload`` and pull the array out.

    The final line being truncated does not lose any earlier rows.
    """

    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:jsonl|json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    items: list[dict] = []
    seen_any_object_line = False
    for line in cleaned.splitlines():
        line = line.strip()
        if not line:
            continue
        if not (line.startswith("{") and ("}" in line or line.endswith(",") or line.endswith(""))):
            continue
        seen_any_object_line = True
        # Strip trailing JSONL noise like a comma between lines.
        candidate = line.rstrip(",")
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            try:
                from json_repair import repair_json  # type: ignore[import-not-found]

                parsed = repair_json(candidate, return_objects=True)
            except Exception:  # noqa: BLE001
                continue
        if isinstance(parsed, dict):
            items.append(parsed)
        elif isinstance(parsed, list):
            items.extend(d for d in parsed if isinstance(d, dict))

    if items:
        return items

    # Legacy fallback: single big JSON object/array with ``item_key``.
    if not seen_any_object_line:
        try:
            payload = extract_json_payload(text)
        except ValueError:
            return []
        if isinstance(payload, list):
            return [d for d in payload if isinstance(d, dict)]
        if isinstance(payload, dict) and item_key and isinstance(payload.get(item_key), list):
            return [d for d in payload[item_key] if isinstance(d, dict)]
    return items
