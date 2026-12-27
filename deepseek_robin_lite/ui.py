"""Local Robin-lite Web UI with Qoder and optional personal model connections.

Run ``python -m deepseek_robin_lite.ui`` and open http://127.0.0.1:7860.
Use ``--classic`` for the original Gradio cycle workflow.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any

from filelock import FileLock, Timeout

from deepseek_robin_lite.cli import format_run_error
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.qoder import MODELS, normalize_model
from deepseek_robin_lite.runner import run_next_cycle, run_robin_lite
from deepseek_robin_lite.utils import load_runs_index, read_run_id, resolve_run_dir_or_id

if TYPE_CHECKING:
    import gradio as gr

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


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
# Process-global state for the single in-flight run.
_run_state: dict[str, Any] = {
    "running": False,
    "run_dir": None,
    "started_at": None,
    "error": None,
    "thread": None,
    "finished_at": None,
}
_state_lock = threading.Lock()

MODEL_NAMES = {"deepseek": "DeepSeek", "kimi": "Kimi", "glm": "GLM", "minimax": "MiniMax"}


def _input_paths(files: list[Any] | None) -> list[str]:
    return [str(f if isinstance(f, (str, os.PathLike)) else f.name) for f in (files or []) if f]


def _set_run_dir(path: Path) -> None:
    with _state_lock:
        _run_state["run_dir"] = path


def _launch_background(
    operation: Callable[[], Path], *, run_dir: Path | None = None
) -> str:
    def worker() -> None:
        try:
            _set_run_dir(operation())
        except (Exception, SystemExit) as exc:
            with _state_lock:
                _run_state["error"] = format_run_error(exc)
        finally:
            with _state_lock:
                _run_state["finished_at"] = time.time()
                _run_state["running"] = False

    with _state_lock:
        if _run_state["running"]:
            return "⚠️ 已有任务正在运行，请等它完成"
        thread = threading.Thread(target=worker, daemon=True)
        _run_state.update(
            running=True, run_dir=run_dir, started_at=time.time(), finished_at=None,
            error=None, thread=thread,
        )
        try:
            thread.start()
        except RuntimeError as exc:
            _run_state.update(running=False, error=format_run_error(exc))
            return "❌ 后台任务启动失败"
    return "🚀 已启动，右侧进度每 5 秒刷新"


def _start_pipeline(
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
    config = RobinLiteConfiguration(
        question_goal=goal,
        disease_name=disease,
        candidate_generation_goal=candidate_goal,
        evidence_file_paths=_input_paths(evidence_files),
        data_file_paths=_input_paths(data_files),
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
        model=normalize_model(model),
        max_tokens=int(max_tokens),
        max_concurrent_requests=int(max_concurrent),
        dry_run=bool(dry_run),
    )

    return _launch_background(
        lambda: run_robin_lite(config, settings, on_run_dir=_set_run_dir),
    )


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
    return "\n".join(lines)


def _read_progress_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _format_progress() -> tuple[str, dict, str]:
    """Returns (progress markdown, metrics dict, output dir HTML)."""

    with _state_lock:
        running = _run_state["running"]
        run_dir = _run_state["run_dir"]
        started_at = _run_state["started_at"]
        finished_at = _run_state["finished_at"]
        error = _run_state["error"]

    if not running and not run_dir and not error:
        return ("（空闲，等待启动）", {}, "")

    elapsed = (finished_at or time.time()) - started_at if started_at else 0
    if run_dir is None:
        if error:
            return (f"❌ 启动失败：{escape(error)}", {}, "")
        return (f"⏳ 初始化中（{elapsed:.0f}s）", {}, "")

    run_dir = Path(run_dir)
    stages = _read_progress_json(run_dir / "stage_done.json")
    metrics = _read_progress_json(run_dir / "run_metrics.json")
    last_cycle = max(
        (int(p.name[6:]) for p in run_dir.glob("cycle_*") if p.is_dir() and p.name[6:].isdecimal()),
        default=1,
    )
    cycle_dir = run_dir / f"cycle_{last_cycle}"
    status = _read_progress_json(cycle_dir / "status.json")
    config = _read_progress_json(cycle_dir / "manifest.json").get("config")
    if not isinstance(config, dict):
        config = {}
    if not running and not error and status.get("status") != "completed":
        error = f"Cycle {last_cycle} 未完成。请查看本轮 status.json 和 debug/robin.log。"

    # v2.1.1: RUN ID 显示
    run_id = read_run_id(run_dir) or "(unknown)"

    cycle_keys_by_idx: dict[int, list[str]] = {}
    for key in stages:
        cycle_key = key.partition(".")[0]
        if cycle_key.startswith("cycle_") and cycle_key[6:].isdecimal():
            cycle_keys_by_idx.setdefault(int(cycle_key[6:]), []).append(key)

    status_emoji = "✅" if not running and not error else ("❌" if error else "⏳")
    title = (
        f"### 🔑 RUN ID: `{run_id}`  ← 复制保存\n\n"
        f"{status_emoji} 最新 Cycle: **{last_cycle}**  •  已运行 {elapsed/60:.1f} 分钟"
    )

    stage_lines = [""]
    if status.get("model") in MODELS.values():
        stage_lines.append(f"本轮模型：`{status['model']}`")
    if status.get("dry_run"):
        stage_lines.append("**模拟运行（Dry-run），仅用于验证流程。**")
    for idx in sorted(cycle_keys_by_idx.keys()):
        done = cycle_keys_by_idx[idx]
        done_short = {k.split(".", 1)[1] if "." in k else k for k in done}
        has_round_2 = any(s.startswith("round_2.") for s in done_short)
        expect_round_2 = has_round_2 or (
            idx == last_cycle and "summary" not in done_short
            and config.get("round_2_enabled") and config.get("closed_loop_update")
            and bool(config.get("data_file_paths"))
        )
        expected = [
            s for s in PER_CYCLE_STAGES
            if (s != "cross_cycle_reflection" or idx > 1) and (expect_round_2 or not s.startswith("round_2."))
        ]
        # round 子阶段如 cycle_1.round_1.candidates 在 done 集合里去掉 cycle_前缀后是 round_1.candidates
        n_done = len([s for s in expected if s in done_short])
        pct = int(100 * n_done / max(1, len(expected)))
        bar = "█" * (pct // 5) + "░" * (20 - pct // 5)
        stage_lines.append(f"### Cycle {idx} — {n_done}/{len(expected)} 阶段（{pct}%）")
        stage_lines.append(f"`{bar}` {pct}%")
    if not running and not error and "integrated_report" in stages:
        stage_lines.append("")
        stage_lines.append("✓ 跨 cycle 整合报告已生成")

    if error:
        stage_lines.extend(["", "**错误：**", "```", error.replace("```", ""), "```"])
    elif not running and stages:
        next_idx = last_cycle + 1
        stage_lines.extend([
            "",
            f"🎉 **Cycle {last_cycle} 完成。**",
            f"📋 实验建议见 `cycle_{last_cycle}/experimental_recommendations.md`",
            f"上传新数据后，点 **恢复或继续 Cycle** 开始 Cycle {next_idx}。",
        ])

    progress_md = title + "\n" + "\n".join(stage_lines)

    # 关键文件链接
    suffix = "_experimental" if (cycle_dir / "ranked_therapeutic_candidates_experimental.csv").exists() else ""
    key_files = [
        ("README.md", "运行说明"),
        (f"cycle_{last_cycle}/status.json", "本轮运行状态"),
        (f"cycle_{last_cycle}/experimental_recommendations.md", f"Cycle {last_cycle} 实验建议 ⭐"),
        (f"cycle_{last_cycle}/cycle_{last_cycle}_summary.md", f"Cycle {last_cycle} 摘要"),
        (f"cycle_{last_cycle}/therapeutic_candidates_summary{suffix}.txt", "本轮候选汇总"),
        (f"cycle_{last_cycle}/ranked_therapeutic_candidates{suffix}.csv", "本轮候选排名"),
        (f"cycle_{last_cycle}/closed_loop/experimental_feedback_update.md", "闭环反馈"),
    ]
    if not running and not error:
        key_files.insert(0, ("ROBIN_LITE_FULL_REPORT.md", "跨 cycle 整合报告"))
    if last_cycle >= 2:
        key_files.insert(2, (f"cycle_{last_cycle}/cross_cycle_reflection.md", f"Cycle {last_cycle} 跨 cycle 反思 ⭐"))

    html_lines = [f"<div><strong>输出目录：</strong><code>{escape(str(run_dir.resolve()))}</code></div>", "<ul>"]
    for rel, label in key_files:
        path = run_dir / rel
        if path.exists():
            html_lines.append(f'<li>{label} — <code>{rel}</code></li>')
        else:
            html_lines.append(f'<li style="color:#999">{label} — <code>{rel}</code>（未生成）</li>')
    html_lines.append("</ul>")
    output_html = "\n".join(html_lines)

    return (progress_md, metrics, output_html)


def _start_next_cycle(
    run_id_or_path: str,
    new_data_files: list[Any] | None,
    output_base_dir: str,
    model: str,
    max_tokens: int,
    max_concurrent: int,
    dry_run: bool,
    override_limits: bool = False,
):
    """Resume interrupted runs, or start a new cycle when new data are supplied."""
    if run_id_or_path and run_id_or_path.strip():
        try:
            prev_run_dir = resolve_run_dir_or_id(run_id_or_path.strip(), output_base_dir)
        except (ValueError, OSError, SystemExit):
            return "❌ 找不到该 RUN ID 或路径，请检查输出根目录和 RUN 列表。"
    else:
        with _state_lock:
            prev_run_dir = _run_state["run_dir"]
    if not prev_run_dir:
        return "❌ 找不到上一个 run。先填 RUN ID 或跑 Cycle 1"
    data_paths = _input_paths(new_data_files)
    settings_overrides = {
        "model": normalize_model(model),
        "dry_run": bool(dry_run),
    }
    if override_limits:
        settings_overrides.update(max_tokens=int(max_tokens), max_concurrent_requests=int(max_concurrent))
    return _launch_background(
        lambda: run_next_cycle(
            prev_run_dir, data_paths, settings_overrides=settings_overrides, output_base_dir=output_base_dir,
        ),
        run_dir=prev_run_dir,
    )


def build_app(output_base_dir: str = "robin_output") -> gr.Blocks:
    """Build the classic Gradio app without importing Gradio in the default UI."""
    import gradio as gr

    with gr.Blocks(title="Robin-lite · Qoder") as app:
        gr.Markdown("# Robin-lite · Qoder")

        with gr.Row():
            # =================== 左侧：输入表单 ===================
            with gr.Column(scale=3):
                model = gr.Dropdown(
                    choices=[(f"{MODEL_NAMES[alias]} ({model_id})", alias) for alias, model_id in MODELS.items()],
                    value="deepseek",
                    label="本机 Qoder 模型",
                    info="真实运行会将研究问题、证据片段和数据摘要发给所选模型，请先脱敏。",
                )
                dry_run = gr.Checkbox(value=False, label="Dry-run（不调用模型）")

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
                    label="本地证据文件（md/txt/pdf/csv/tsv/json）",
                    file_count="multiple",
                    file_types=[".md", ".txt", ".pdf", ".csv", ".tsv", ".json"],
                )
                data_files = gr.File(
                    label="实验数据文件（CSV/TSV/FCS）",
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
                            value=output_base_dir,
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
                        use_fulltext = gr.Checkbox(value=True, label="获取文献全文")
                        validate_dois = gr.Checkbox(value=True, label="DOI 校验")
                    with gr.Row():
                        max_tokens = gr.Slider(1500, 8000, value=6500, step=500, label="max_tokens")
                        max_concurrent = gr.Slider(1, 4, value=2, step=1, label="并发请求数")

                run_btn = gr.Button("🚀 启动 Cycle 1（新 run）", variant="primary", size="lg")
                start_status = gr.Markdown("")

                gr.Markdown("---")
                gr.Markdown("## 🔄 恢复或继续 Cycle")
                gr.Markdown(
                    "恢复未完成的 Cycle 时沿用原模型和参数，不上传新数据。"
                    "已完成时需上传新数据，可切换模型。Dry-run 设置须与原任务一致。"
                )

                recent_runs_md = gr.Markdown(_format_recent_runs(output_base_dir))
                refresh_runs_btn = gr.Button("🔃 刷新 RUN 列表", size="sm")

                next_run_id_input = gr.Textbox(
                    label="RUN ID（从上方列表复制；留空 = 当前 active run）",
                    placeholder="例: dryamd-K9Q2X8",
                )
                next_cycle_data = gr.File(
                    label="新数据（开启下一轮时必填）",
                    file_count="multiple",
                    file_types=[".csv", ".tsv", ".fcs"],
                )
                override_limits = gr.Checkbox(value=False, label="使用上方 token 和并发设置覆盖原配置")
                next_cycle_btn = gr.Button("🔄 恢复或继续 Cycle", variant="secondary", size="lg")
                next_cycle_status = gr.Markdown("")

            # =================== 右侧：进度 + 输出 ===================
            with gr.Column(scale=2):
                gr.Markdown("## 实时进度")
                progress_md = gr.Markdown("（空闲，等待启动）")
                metrics_json = gr.JSON(label="Token usage / cache / retries", value={})
                output_html = gr.HTML(value="")

        # 启动按钮：把所有字段送入 _start_pipeline
        run_btn.click(
            _start_pipeline,
            inputs=[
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
            inputs=[next_run_id_input, next_cycle_data, output_base,
                    model, max_tokens, max_concurrent, dry_run, override_limits],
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


def _check_local_address(server_name: str, server_port: int, share: bool = False) -> None:
    if share or server_name not in LOCAL_HOSTS:
        raise ValueError("Web UI 会读写本机文件，仅允许本机访问，不能公开分享。")
    if not 1 <= server_port <= 65535:
        raise ValueError("端口必须在 1 到 65535 之间。")


def launch_app(
    server_name: str = "127.0.0.1",
    server_port: int = 7860,
    share: bool = False,
    *,
    output_base_dir: str = "robin_output",
):
    """Launch the classic Gradio UI for existing Python callers."""
    _check_local_address(server_name, server_port, share)
    import gradio as gr

    _bypass_proxy_for_localhost()
    app = build_app(output_base_dir)
    app.queue()
    app.launch(
        server_name=server_name,
        server_port=server_port,
        share=share,
        inbrowser=True,
        theme=gr.themes.Soft(),
    )


def _launch_agent(server_name: str, server_port: int, output_base_dir: str) -> None:
    _check_local_address(server_name, server_port)
    import uvicorn

    from deepseek_robin_lite.web_api import create_app

    output_dir = Path(output_base_dir).expanduser().resolve()
    state_dir = output_dir / ".agent"
    lock_path = state_dir / "server.lock"
    if state_dir.is_symlink() or lock_path.is_symlink():
        raise ValueError(".agent 目录和服务锁不能使用符号链接。")
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # App construction may recover interrupted work; it must also be exclusive.
    with FileLock(lock_path, timeout=0, mode=0o600):
        app = create_app(state_dir, output_dir)
        uvicorn.run(
            app, host=server_name, port=server_port, workers=1,
            proxy_headers=False, access_log=False, ws="none",
        )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `deepseek-robin-lite-ui` / `python -m deepseek_robin_lite.ui`."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="deepseek-robin-lite-ui",
        description="Robin-lite 本机网页 Agent（Qoder、WorkBuddy 或自定义 API）",
    )
    parser.add_argument("--host", default="127.0.0.1", choices=LOCAL_HOSTS, help="本机监听地址")
    parser.add_argument("--port", type=int, default=7860, help="端口（默认 7860）")
    parser.add_argument("--output-base-dir", default="robin_output", help="输出根目录（默认 robin_output）")
    parser.add_argument("--classic", action="store_true", help="使用原版 Gradio 界面")
    args = parser.parse_args(argv)
    try:
        if args.classic:
            launch_app(args.host, args.port, output_base_dir=args.output_base_dir)
        else:
            _launch_agent(args.host, args.port, args.output_base_dir)
    except Timeout:
        parser.error("该输出目录的 .agent 已有服务在运行，请关闭它或更换 --output-base-dir。")
    except (OSError, ValueError) as exc:
        parser.error(format_run_error(exc))
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys
    sys.exit(main())
