"""Gradio Web UI for DeepSeek Robin-lite.

Launch:

    python -m deepseek_robin_lite.ui

Then open http://localhost:7860 in a browser. The UI runs the pipeline in
a background thread and polls ``stage_done.json`` + ``run_metrics.json`` for
live progress, so a multi-hour wet run does not require keeping the browser
tab focused.

Only one run can be active at a time per process.
"""

from __future__ import annotations

import json
import os
import threading
import time
import traceback
from pathlib import Path
from typing import Any

import gradio as gr

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.runner import run_next_cycle, run_robin_lite
from deepseek_robin_lite.utils import load_runs_index, read_run_id


# v2.1: Per-cycle expected stages. UI shows progress per cycle.
PER_CYCLE_STAGES = [
    "data_analysis",
    "cross_cycle_reflection",  # cycle >= 2 only
    "research_framing",
    "literature",
    "mechanistic_map",
    "round_1.candidates",
    "round_1.falcon_candidates",
    "round_1.candidate_ranking",
    "round_1.assays",
    "round_1.falcon_assays",
    "round_1.assay_ranking",
    "closed_loop",
    "round_2.candidates",
    "round_2.falcon_candidates",
    "round_2.candidate_ranking",
    "round_2.assays",
    "round_2.falcon_assays",
    "round_2.assay_ranking",
    "experimental_recommendations",
    "summary",
]
GLOBAL_STAGES = ["integrated_report"]


# Process-global state for the single in-flight run.
_run_state: dict[str, Any] = {
    "running": False,
    "run_dir": None,
    "started_at": None,
    "error": None,
    "thread": None,
    "output_base_dir": None,
    "output_label": None,
}
_state_lock = threading.Lock()

# LLM 通道预设。新增 provider 时在这里加一行即可，UI 的单选框会自动带出来。
# 注意：base_url 不要带 /chat/completions —— OpenAI SDK 会自己拼这个后缀。
PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "DeepSeek": {
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-v4-pro",
    },
    "GLM-5.1（交大）": {
        "base_url": "https://models.sjtu.edu.cn/api/v1",
        "model": "glm-5.1",
    },
}
DEFAULT_PROVIDER = "DeepSeek"


def _apply_provider(provider: str):
    """根据选中的通道，回填 base_url 和 model 两个输入框。"""
    preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS[DEFAULT_PROVIDER])
    return preset["base_url"], preset["model"]


def _start_pipeline(
    api_key: str,
    base_url: str,
    goal: str,
    disease: str,
    candidate_goal: str,
    evidence_files: list[Any] | None,
    data_files: list[Any] | None,
    email: str,
    output_base_dir: str,
    output_label: str,
    literature_queries: int,
    candidates: int,
    assays: int,
    ranking_pairs: int,
    falcon_subqueries: int,
    falcon_top_k: int,
    round_2_enabled: bool,
    use_fulltext: bool,
    validate_dois: bool,
    model: str,
    max_tokens: int,
    max_concurrent: int,
    dry_run: bool,
):
    if not goal.strip():
        return "❌ 必须填写研究目标"
    if not dry_run and not api_key.strip():
        return "❌ 必须填写 API Key（或勾选 Dry-run 仅验证 pipeline）"

    with _state_lock:
        if _run_state["running"]:
            return "⚠️ 已有任务正在运行，等它完成或刷新页面"
        _run_state["running"] = True
        _run_state["run_dir"] = None
        _run_state["started_at"] = time.time()
        _run_state["error"] = None
        _run_state["output_base_dir"] = output_base_dir
        _run_state["output_label"] = output_label or "deepseek_robin_lite_ui"

    evidence_paths = [f.name for f in (evidence_files or []) if f]
    data_paths = [f.name for f in (data_files or []) if f]

    config = RobinLiteConfiguration(
        question_goal=goal,
        disease_name=disease,
        candidate_generation_goal=candidate_goal,
        evidence_file_paths=evidence_paths,
        data_file_paths=data_paths,
        output_label=output_label or "deepseek_robin_lite_ui",
        output_base_dir=output_base_dir,
        literature_query_count=int(literature_queries),
        candidate_count=int(candidates),
        assay_count=int(assays),
        ranking_pair_count=int(ranking_pairs),
        falcon_subqueries=int(falcon_subqueries),
        falcon_per_subquery_top_k=int(falcon_top_k),
        round_2_enabled=bool(round_2_enabled),
        use_fulltext_round2=bool(use_fulltext),
        validate_dois=bool(validate_dois),
        literature_email=email or "",
    )
    settings = DeepSeekSettings(
        api_key=(api_key.strip() or None),  # in-memory only; never persisted
        base_url=(base_url.strip() or "https://api.deepseek.com"),
        model=model,
        max_tokens=int(max_tokens),
        max_concurrent_requests=int(max_concurrent),
        dry_run=bool(dry_run),
    )

    def worker() -> None:
        try:
            run_dir = run_robin_lite(config, settings)
            with _state_lock:
                _run_state["run_dir"] = run_dir
        except Exception as exc:  # noqa: BLE001
            with _state_lock:
                _run_state["error"] = f"{exc}\n\n{traceback.format_exc()}"
        finally:
            with _state_lock:
                _run_state["running"] = False

    thread = threading.Thread(target=worker, daemon=True)
    _run_state["thread"] = thread
    thread.start()
    return "🚀 已启动，向右侧看进度（每 5 秒自动刷新）"


def _format_recent_runs(output_base_dir: str, limit: int = 20) -> str:
    """生成「最近 runs」列表的 markdown，给 UI 主页用。"""
    base = Path(output_base_dir).expanduser()
    if not base.exists():
        return f"(还没有任何 run。`{base}` 不存在)"
    index = load_runs_index(base)
    if not index:
        return f"(还没有任何 run。运行 Cycle 1 后这里会出现「点击复制 ID」列表)"
    rows = sorted(
        index.items(),
        key=lambda kv: kv[1].get("last_updated", ""),
        reverse=True,
    )[:limit]
    lines = ["| RUN ID | Cycle | 疾病 | 上次更新 |", "|---|---:|---|---|"]
    for run_id, meta in rows:
        disease = (meta.get("disease_name") or "(未指定)")[:40]
        last_cycle = meta.get("last_cycle", "?")
        updated = (meta.get("last_updated") or "")[:16].replace("T", " ")
        lines.append(f"| `{run_id}` | {last_cycle} | {disease} | {updated} |")
    return "\n".join(lines) + "\n\n**复制上面任一 ID** 粘到下方「继续 Cycle」区即可接力。"


def _resolve_run_id_to_path(run_id_or_path: str, output_base_dir: str) -> Path | None:
    """UI 用：把用户在「继续 cycle」框输入的字符串解析为路径。"""
    if not run_id_or_path.strip():
        return None
    from deepseek_robin_lite.utils import resolve_run_dir_or_id
    try:
        return resolve_run_dir_or_id(run_id_or_path.strip(), output_base_dir)
    except SystemExit:
        return None


def _latest_run_dir(output_base_dir: str, output_label: str) -> Path | None:
    base = Path(output_base_dir)
    if not base.exists():
        return None
    candidates = sorted(
        base.glob(f"{output_label or 'deepseek_robin_lite_ui'}_*"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def _format_progress() -> tuple[str, dict, str]:
    """Returns (progress markdown, metrics dict, output dir HTML)."""

    with _state_lock:
        running = _run_state["running"]
        run_dir = _run_state["run_dir"]
        started_at = _run_state["started_at"]
        error = _run_state["error"]
        output_base = _run_state["output_base_dir"]
        output_label = _run_state["output_label"]

    if not running and not run_dir and not error:
        return ("（空闲，等待启动）", {}, "")

    if run_dir is None and output_base:
        run_dir = _latest_run_dir(output_base, output_label)

    if run_dir is None:
        elapsed = time.time() - started_at if started_at else 0
        return (f"⏳ 初始化中（{elapsed:.0f}s）", {}, "")

    run_dir = Path(run_dir)
    stage_path = run_dir / "stage_done.json"
    metrics_path = run_dir / "run_metrics.json"
    stages: dict[str, str] = {}
    if stage_path.exists():
        try:
            stages = json.loads(stage_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            stages = {}
    metrics: dict[str, Any] = {}
    if metrics_path.exists():
        try:
            metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            metrics = {}

    elapsed = time.time() - started_at if started_at else 0

    # 按 cycle 分组
    cycle_dirs = sorted(run_dir.glob("cycle_*"), key=lambda p: int(p.name.split("_")[1]))
    last_cycle = int(cycle_dirs[-1].name.split("_")[1]) if cycle_dirs else 1

    # v2.1.1: RUN ID 显示
    run_id = read_run_id(run_dir) or "(unknown)"

    cycle_keys_by_idx: dict[int, list[str]] = {}
    for key in stages:
        if key.startswith("cycle_"):
            idx = int(key.split(".")[0].split("_")[1])
            cycle_keys_by_idx.setdefault(idx, []).append(key)

    status_emoji = "✅" if not running and not error else ("❌" if error else "⏳")
    title = (
        f"### 🔑 RUN ID: `{run_id}`  ← 复制保存\n\n"
        f"{status_emoji} 最新 Cycle: **{last_cycle}**  •  已运行 {elapsed/60:.1f} 分钟"
    )

    stage_lines = [""]
    for idx in sorted(cycle_keys_by_idx.keys()):
        # 期望阶段数（cycle 1 没有 cross_cycle_reflection）
        expected = [s for s in PER_CYCLE_STAGES if not (s == "cross_cycle_reflection" and idx == 1)]
        done = cycle_keys_by_idx[idx]
        done_short = {k.split(".", 1)[1] if "." in k else k for k in done}
        # round 子阶段如 cycle_1.round_1.candidates 在 done 集合里去掉 cycle_前缀后是 round_1.candidates
        n_done = len([s for s in expected if s in done_short])
        pct = int(100 * n_done / max(1, len(expected)))
        bar = "█" * (pct // 5) + "░" * (20 - pct // 5)
        stage_lines.append(f"### Cycle {idx} — {n_done}/{len(expected)} 阶段（{pct}%）")
        stage_lines.append(f"`{bar}` {pct}%")
    if "integrated_report" in stages:
        stage_lines.append("")
        stage_lines.append("✓ 跨 cycle 整合报告已生成")

    if error:
        stage_lines.extend(["", "**错误：**", "```", error[:2000], "```"])
    elif not running and stages:
        next_idx = last_cycle + 1
        stage_lines.extend([
            "",
            f"🎉 **Cycle {last_cycle} 完成。**",
            f"📋 实验建议见 `cycle_{last_cycle}/experimental_recommendations.md`",
            f"📥 做完湿实验后，下方上传新数据，点 **启动 Cycle {next_idx}**。",
        ])

    progress_md = title + "\n" + "\n".join(stage_lines)

    # 关键文件链接
    key_files = [
        ("ROBIN_LITE_FULL_REPORT.md", "跨 cycle 整合报告"),
        (f"cycle_{last_cycle}/experimental_recommendations.md", f"Cycle {last_cycle} 实验建议 ⭐"),
        (f"cycle_{last_cycle}/cycle_{last_cycle}_summary.md", f"Cycle {last_cycle} 摘要"),
        ("therapeutic_candidates_summary_experimental.txt", "最新候选汇总（顶层）"),
        ("ranked_therapeutic_candidates_experimental.csv", "最新候选排名（顶层）"),
        (f"cycle_{last_cycle}/closed_loop/experimental_feedback_update.md", "闭环反馈"),
    ]
    if last_cycle >= 2:
        key_files.insert(2, (f"cycle_{last_cycle}/cross_cycle_reflection.md", f"Cycle {last_cycle} 跨 cycle 反思 ⭐"))

    html_lines = [f"<div><strong>输出目录：</strong><code>{run_dir.resolve()}</code></div>", "<ul>"]
    for rel, label in key_files:
        path = run_dir / rel
        if path.exists():
            html_lines.append(f'<li><a href="file://{path.resolve()}" target="_blank">{label}</a> — <code>{rel}</code></li>')
        else:
            html_lines.append(f'<li style="color:#999">{label} — <code>{rel}</code>（未生成）</li>')
    html_lines.append("</ul>")
    output_html = "\n".join(html_lines)

    return (progress_md, metrics, output_html)


def _start_next_cycle(
    run_id_or_path: str,
    new_data_files: list[Any] | None,
    api_key: str,
    base_url: str,
    output_base_dir: str,
    model: str,
    max_tokens: int,
    max_concurrent: int,
    dry_run: bool,
):
    """从 RUN_ID（或路径）起 Cycle N+1，用新上传的数据。"""

    with _state_lock:
        if _run_state["running"]:
            return "⚠️ 上一个 cycle 还在跑"

    # 优先用 run_id_or_path（用户手填或从列表点出来的）；否则 fallback 到 _run_state["run_dir"]
    prev_run_dir = None
    if run_id_or_path and run_id_or_path.strip():
        prev_run_dir = _resolve_run_id_to_path(run_id_or_path, output_base_dir)
        if prev_run_dir is None:
            return f"❌ 找不到 RUN ID 或路径：`{run_id_or_path}`。运行 `cli list-runs` 看所有 ID。"
    else:
        with _state_lock:
            prev_run_dir = _run_state["run_dir"]
            if prev_run_dir is None and _run_state["output_base_dir"]:
                prev_run_dir = _latest_run_dir(_run_state["output_base_dir"], _run_state["output_label"])
    if not prev_run_dir:
        return "❌ 找不到上一个 run。先填 RUN ID 或跑 Cycle 1"
    if not dry_run and not api_key.strip():
        return "❌ 必须填写 API Key"
    data_paths = [f.name for f in (new_data_files or []) if f]
    if not data_paths:
        return "❌ 必须上传新湿实验数据"

    settings = DeepSeekSettings(
        api_key=(api_key.strip() or None),
        base_url=(base_url.strip() or PROVIDER_PRESETS[DEFAULT_PROVIDER]["base_url"]),
        model=model,
        max_tokens=int(max_tokens),
        max_concurrent_requests=int(max_concurrent),
        dry_run=bool(dry_run),
    )

    with _state_lock:
        _run_state["running"] = True
        _run_state["started_at"] = time.time()
        _run_state["error"] = None

    # 把 run_state 切到这个 run（让进度区跟踪它）
    with _state_lock:
        _run_state["run_dir"] = prev_run_dir
        _run_state["output_base_dir"] = str(prev_run_dir.parent)
        _run_state["output_label"] = prev_run_dir.name.rsplit("_", 2)[0]
        _run_state["running"] = True
        _run_state["started_at"] = time.time()
        _run_state["error"] = None

    def worker() -> None:
        try:
            run_next_cycle(prev_run_dir, data_paths, settings, output_base_dir=output_base_dir)
        except Exception as exc:  # noqa: BLE001
            with _state_lock:
                _run_state["error"] = f"{exc}\n\n{traceback.format_exc()}"
        finally:
            with _state_lock:
                _run_state["running"] = False

    thread = threading.Thread(target=worker, daemon=True)
    _run_state["thread"] = thread
    thread.start()
    return f"🚀 启动新 cycle from `{read_run_id(prev_run_dir) or prev_run_dir.name}`，向上看进度（每 5 秒刷新）"


def build_app() -> gr.Blocks:
    with gr.Blocks(title="DeepSeek Robin-lite") as app:
        gr.Markdown("# 🧬 DeepSeek Robin-lite")
        gr.Markdown(
            "Robin 风格的科研发现 agent — 真实 PubMed/Crossref/S2 检索 + DeepSeek 推理 + 闭环 Round 2 + 数据驱动假设。"
            " 填写下方表单后点击 **启动**，右侧自动刷新进度。"
        )

        with gr.Row():
            # =================== 左侧：输入表单 ===================
            with gr.Column(scale=3):
                gr.Markdown("## 🔐 LLM 连接")
                gr.Markdown(
                    "**API Key 只存在浏览器→后端内存里，不写到任何日志/文件。** "
                    "页面关掉或重启服务后需要重新输入。"
                )
                provider = gr.Radio(
                    choices=list(PROVIDER_PRESETS.keys()),
                    value=DEFAULT_PROVIDER,
                    label="LLM 通道 / Provider",
                    info="切换会自动回填下面的 Base URL 和「高级参数」里的模型名",
                )
                api_key = gr.Textbox(
                    label="API Key *",
                    placeholder="sk-...",
                    type="password",
                    info="DeepSeek：https://platform.deepseek.com ；GLM-5.1：用交大通道（models.sjtu.edu.cn）的 key",
                )
                base_url = gr.Textbox(
                    label="Base URL（切换通道会自动填，一般不用改）",
                    value=PROVIDER_PRESETS[DEFAULT_PROVIDER]["base_url"],
                )

                gr.Markdown("## 必填")
                goal = gr.Textbox(
                    label="研究目标 (question_goal) *",
                    placeholder="例：Identify therapeutic candidates for dry AMD that enhance RPE phagocytosis",
                    lines=3,
                )
                disease = gr.Textbox(
                    label="疾病/系统名 (disease_name)",
                    placeholder="例：dry age-related macular degeneration",
                )
                candidate_goal = gr.Textbox(
                    label="候选生成具体目标 (candidate_generation_goal)",
                    placeholder="例：find small molecules that restore RPE phagocytosis",
                )

                gr.Markdown("## 输入文件（可选）")
                evidence_files = gr.File(
                    label="本地证据文件（md/txt/pdf/csv/tsv）— 拖拽上传",
                    file_count="multiple",
                    file_types=[".md", ".txt", ".pdf", ".csv", ".tsv", ".json"],
                )
                data_files = gr.File(
                    label="实验数据文件（CSV/TSV/FCS，用于触发 Round 2 闭环）",
                    file_count="multiple",
                    file_types=[".csv", ".tsv", ".fcs"],
                )
                email = gr.Textbox(
                    label="联系邮箱（NCBI/Unpaywall politeness header）",
                    placeholder="researcher@example.org",
                )

                with gr.Accordion("⚙️ 高级参数", open=False):
                    with gr.Row():
                        output_base = gr.Textbox(
                            label="输出根目录",
                            value="robin_output",
                        )
                        output_label = gr.Textbox(
                            label="输出标签",
                            value="deepseek_robin_lite_ui",
                        )
                    with gr.Row():
                        literature_queries = gr.Slider(1, 20, value=5, step=1, label="文献查询数")
                        candidates = gr.Slider(1, 30, value=8, step=1, label="候选数")
                        assays = gr.Slider(1, 15, value=5, step=1, label="实验数")
                    with gr.Row():
                        ranking_pairs = gr.Slider(1, 300, value=20, step=1, label="排序 pair 数")
                        falcon_subqueries = gr.Slider(1, 10, value=5, step=1, label="Falcon 子查询数")
                        falcon_top_k = gr.Slider(1, 10, value=4, step=1, label="每子查询论文数")
                    with gr.Row():
                        round_2_enabled = gr.Checkbox(value=True, label="启用 Round 2 闭环")
                        use_fulltext = gr.Checkbox(value=True, label="Round 2 抓全文")
                        validate_dois = gr.Checkbox(value=True, label="DOI 校验")
                    with gr.Row():
                        model = gr.Textbox(value=PROVIDER_PRESETS[DEFAULT_PROVIDER]["model"], label="模型名（切换通道会自动填）")
                        max_tokens = gr.Slider(1500, 8000, value=6500, step=500, label="max_tokens")
                        max_concurrent = gr.Slider(1, 5, value=2, step=1, label="并发请求数")
                    dry_run = gr.Checkbox(value=False, label="Dry-run（不调用 DeepSeek，只验证 pipeline）")

                run_btn = gr.Button("🚀 启动 Cycle 1（新 run）", variant="primary", size="lg")
                start_status = gr.Markdown("")

                gr.Markdown("---")
                gr.Markdown("## 🔄 启动下一个 Cycle")
                gr.Markdown(
                    "Cycle N 完成后，做完湿实验，**回到这里**，选要接力哪个 RUN，"
                    "上传新数据，点按钮。"
                )

                recent_runs_md = gr.Markdown(_format_recent_runs("robin_output"))
                refresh_runs_btn = gr.Button("🔃 刷新 RUN 列表", size="sm")

                next_run_id_input = gr.Textbox(
                    label="RUN ID（从上方列表复制；留空 = 当前 active run）",
                    placeholder="例: dryamd-K9Q2X8",
                )
                next_cycle_data = gr.File(
                    label="新湿实验数据（必填）",
                    file_count="multiple",
                    file_types=[".csv", ".tsv", ".fcs"],
                )
                next_cycle_btn = gr.Button("🔄 启动下一个 Cycle", variant="secondary", size="lg")
                next_cycle_status = gr.Markdown("")

            # =================== 右侧：进度 + 输出 ===================
            with gr.Column(scale=2):
                gr.Markdown("## 实时进度")
                progress_md = gr.Markdown("（空闲，等待启动）")
                metrics_json = gr.JSON(label="Token usage / cache / retries", value={})
                output_html = gr.HTML(value="")

        # 切换 LLM 通道：自动回填 Base URL + 模型名
        provider.change(
            _apply_provider,
            inputs=[provider],
            outputs=[base_url, model],
        )

        # 启动按钮：把所有字段送入 _start_pipeline
        run_btn.click(
            _start_pipeline,
            inputs=[
                api_key, base_url,
                goal, disease, candidate_goal, evidence_files, data_files, email,
                output_base, output_label,
                literature_queries, candidates, assays, ranking_pairs,
                falcon_subqueries, falcon_top_k,
                round_2_enabled, use_fulltext, validate_dois,
                model, max_tokens, max_concurrent, dry_run,
            ],
            outputs=[start_status],
        )

        # 启动下一 cycle
        next_cycle_btn.click(
            _start_next_cycle,
            inputs=[next_run_id_input, next_cycle_data, api_key, base_url, output_base,
                    model, max_tokens, max_concurrent, dry_run],
            outputs=[next_cycle_status],
        )

        # 刷新最近 runs 列表
        refresh_runs_btn.click(
            _format_recent_runs,
            inputs=[output_base],
            outputs=[recent_runs_md],
        )

        # 进度区每 5 秒自动刷新
        timer = gr.Timer(value=5)
        timer.tick(
            _format_progress,
            inputs=None,
            outputs=[progress_md, metrics_json, output_html],
        )

        gr.Markdown(
            "---\n"
            "**提示：** 完整 wet run（5 queries / 8 候选 / 5 实验 / 20 ranking pairs / Round 2 闭环）"
            "通常需要 30 分钟到几小时（取决于 DeepSeek 网络）。关闭浏览器不会中断后端任务，"
            "再打开页面进度会继续显示。"
        )

    return app


def _bypass_proxy_for_localhost() -> None:
    """v2.1.3: Windows / Clash / V2RayN 等代理常常把 127.0.0.1 也走代理，
    Gradio 启动后调 ``http://127.0.0.1:7860/gradio_api/startup-events`` 会被代理拦截返回 502。
    在 launch 前把 localhost/127.0.0.1 加到 NO_PROXY（保留用户已有内容），并且大小写都设。"""

    existing_upper = os.environ.get("NO_PROXY", "")
    existing_lower = os.environ.get("no_proxy", "")
    combined = ",".join(filter(None, [existing_upper, existing_lower, "localhost,127.0.0.1,0.0.0.0,::1"]))
    # 去重保持顺序
    seen: set[str] = set()
    parts: list[str] = []
    for token in combined.split(","):
        token = token.strip()
        if token and token not in seen:
            seen.add(token)
            parts.append(token)
    final = ",".join(parts)
    os.environ["NO_PROXY"] = final
    os.environ["no_proxy"] = final

    # 检测代理 + 给透明提示
    if any(os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy")):
        print(
            "ℹ️  检测到系统代理；已自动把 localhost/127.0.0.1 加入 NO_PROXY，"
            "防止 Gradio 健康检查走代理被拦截（502）。"
        )


def launch_app(server_name: str = "127.0.0.1", server_port: int = 7860, share: bool = False):
    """Programmatic launch (default values OK)."""
    _bypass_proxy_for_localhost()
    app = build_app()
    app.queue()
    app.launch(
        server_name=server_name,
        server_port=server_port,
        share=share,
        inbrowser=True,
        theme=gr.themes.Soft(),
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `deepseek-robin-lite-ui` / `python -m deepseek_robin_lite.ui`."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="deepseek-robin-lite-ui",
        description="DeepSeek Robin-lite Web UI（Gradio）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=7860, help="端口（默认 7860）")
    parser.add_argument("--share", action="store_true", help="生成公开 URL（Gradio tunnel）")
    args = parser.parse_args(argv)
    launch_app(args.host, args.port, args.share)
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys
    sys.exit(main())
