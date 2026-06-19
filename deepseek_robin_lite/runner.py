"""End-to-end DeepSeek Robin-lite runner with Cycle/Round 嵌套 (v2.1.0).

Cycle = 一次有新湿实验数据的迭代（外环）。
Round = cycle 内 LLM 自我反思（固定 2 轮：Round 1 初步 + closed_loop + Round 2 调整）。

工作模式：
- ``run_robin_lite(config, settings)`` — 新建 run_dir，跑 Cycle 1。
  Cycle 1 跑完停在 ``experimental_recommendations.md``，等用户做湿实验。
- ``run_next_cycle(previous_run_dir, new_data_paths, ...)`` — 从已有 run_dir
  起 Cycle N+1：自动读 previous cycles 的闭环反馈 + 顶级候选 → 跨 cycle 反思
  → Round 1 + closed_loop + Round 2 → 写本 cycle 报告 → 更新顶层快照。

输出双轨：
- ``cycle_N/`` 含每个 cycle 完整产物（演化历史，Robin schema）
- 顶层 ``candidate_hypotheses/``、``ranked_therapeutic_candidates.csv`` 等
  指向 **最后一个 cycle** 的产物（向后兼容 v2.0 / Robin reference 对齐）
"""

from __future__ import annotations

import atexit
import json
import platform
import shutil
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from deepseek_robin_lite.analyses import (
    generate_mechanistic_map,
    generate_research_framing,
)
from deepseek_robin_lite.assays import generate_assays, rank_assays
from deepseek_robin_lite.candidates import generate_candidates, rank_candidates
from deepseek_robin_lite.closed_loop import (
    generate_experimental_feedback,
    write_agent_architecture,
)
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.data_analysis import analyze_data_files
from deepseek_robin_lite.evidence import build_evidence_store
from deepseek_robin_lite.falcon import (
    write_assay_deep_reports,
    write_candidate_deep_reports,
)
from deepseek_robin_lite.literature import generate_literature_reviews
from deepseek_robin_lite.llm import (
    call_deepseek,
    get_metrics_snapshot,
    make_client,
    reset_metrics,
)
from deepseek_robin_lite.prompts import (
    closed_loop_assay_prompt,
    closed_loop_candidate_prompt,
    cross_cycle_reflection_prompt,
    experimental_recommendations_prompt,
    integrated_report_prompt,
)
from deepseek_robin_lite.utils import (
    configure_deepseek_network,
    load_dotenv_if_available,
    make_run_dir,
    read_run_id,
    resolve_run_dir_or_id,
    update_runs_index,
    write_text,
)


# ---------------------------------------------------------------------------
# v2.1.3: Cycle-level safety net + metrics flush guarantees
# ---------------------------------------------------------------------------


def _mark_cycle_failed(run_dir: Path, cycle_index: int, exc: BaseException) -> None:
    """单 cycle 抛异常时调用：写 cycle_failed.txt + 更新 run_metrics.json failures 计数 + 控制台打印
    stack trace。保证已完成产物（之前 cycle、文献、部分候选）都不丢。

    v2.1.4: also mirror the traceback into debug/robin.log so the user has
    *one* central log file regardless of where the failure surfaced.
    """

    from deepseek_robin_lite.debug_log import get_log_path, log_exception  # noqa: PLC0415
    from deepseek_robin_lite.llm import _metrics, _metrics_lock, _persist_metrics  # noqa: PLC0415

    cycle_dir = run_dir / f"cycle_{cycle_index}"
    try:
        cycle_dir.mkdir(exist_ok=True)
    except Exception:
        pass
    fail_path = cycle_dir / "cycle_failed.txt"
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    log_path = get_log_path()
    log_pointer = f"\n详细日志: {log_path}\n" if log_path else ""
    try:
        fail_path.write_text(
            f"Cycle {cycle_index} failed at {datetime.now(timezone.utc).isoformat()}\n\n"
            f"Exception type: {type(exc).__name__}\n"
            f"Exception: {exc}\n\n"
            f"Traceback:\n{tb}\n{log_pointer}",
            encoding="utf-8",
        )
    except Exception as write_exc:
        # 即使写不了 cycle_failed.txt，也至少把这次 meta-failure 记到日志里
        log_exception(
            f"_mark_cycle_failed: could not write {fail_path}", write_exc, echo=False
        )
    log_exception(f"cycle {cycle_index} failed", exc, echo=False)
    with _metrics_lock:
        _metrics["failures"] = _metrics.get("failures", 0) + 1
    _persist_metrics()
    print(
        f"\n❌ Cycle {cycle_index} 失败：{type(exc).__name__}: {exc}\n"
        f"   详情写到 {fail_path}\n"
        + (f"   完整日志：{log_path}\n" if log_path else "")
        + f"   已完成产物保留在 {run_dir}/cycle_{cycle_index}/ 与其他 cycle/ 子目录\n"
        f"   可用 'cli cycle --continue-from <run_id>' 重新跑这一 cycle"
    )


_metrics_atexit_installed = False


def _install_metrics_flush_hooks() -> None:
    """v2.1.3 (revised v2.1.4): atexit-only metrics flush.

    Earlier (v2.1.3) we also registered ``SIGTERM/SIGINT/SIGHUP/SIGBREAK``
    handlers that called ``sys.exit(128 + signum)``. On Windows with the
    Gradio UI worker thread + httpx SOCKS proxy that combination produced a
    silent hang in the candidate-detail stage — Ctrl+C from the user would
    flip the handler into ``sys.exit`` from a non-main thread context where
    it had nowhere to propagate, and the main thread kept blocking on the
    ThreadPoolExecutor join. We've reverted to atexit-only; the per-stage
    safety nets and ``debug/robin.log`` now cover the observability the
    signal handlers were trying to provide.
    """

    global _metrics_atexit_installed
    if _metrics_atexit_installed:
        return
    _metrics_atexit_installed = True
    from deepseek_robin_lite.llm import _persist_metrics  # noqa: PLC0415

    atexit.register(_persist_metrics)


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def run_robin_lite(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings | None = None,
) -> Path:
    """Start a new run; executes Cycle 1 then stops at experimental_recommendations.

    用户接着该做湿实验。回来后用 ``run_next_cycle(run_dir, new_data_paths, ...)``。
    """

    config.validate()
    configure_deepseek_network()
    load_dotenv_if_available()
    settings = settings or DeepSeekSettings()
    client = make_client(settings)
    run_dir = make_run_dir(config.output_label, config.output_base_dir)

    metrics_path = run_dir / "run_metrics.json"
    reset_metrics(metrics_path)
    _install_metrics_flush_hooks()  # v2.1.4: atexit-only
    from deepseek_robin_lite.debug_log import attach_run_dir, log_info  # noqa: PLC0415
    log_path = attach_run_dir(run_dir)
    log_info(f"run_robin_lite: new cycle 1 starting in {run_dir}")
    print(f"📝 Debug log: {log_path}")
    _write_provenance(run_dir, config, settings)
    checkpoint = StageCheckpoint(run_dir / config.stage_checkpoint_filename)

    write_agent_architecture(run_dir)

    config.current_cycle_index = 1
    config.previous_cycles_context = ""
    try:
        _run_one_cycle(
            config=config,
            settings=settings,
            client=client,
            run_dir=run_dir,
            cycle_index=1,
            checkpoint=checkpoint,
        )
    except BaseException as exc:  # noqa: BLE001 v2.1.3 cycle-level safety net (含 KeyboardInterrupt)
        _mark_cycle_failed(run_dir, 1, exc)
        if not isinstance(exc, Exception):
            raise  # KeyboardInterrupt 之类还是让它出去

    _write_global_integrated_report(run_dir, config, settings, client, checkpoint)
    _write_run_readme(run_dir, config, settings, last_cycle_index=1)
    _write_metrics_summary(run_dir)
    # 更新索引：disease/question + last_cycle
    run_id = read_run_id(run_dir)
    if run_id:
        update_runs_index(
            run_dir.parent, run_id,
            disease_name=config.disease_name,
            question_goal=config.question_goal,
            last_cycle=1,
        )
    print(f"Finished Cycle 1. Output directory: {run_dir.resolve()}")
    if run_id:
        print(f"📋 RUN ID: {run_id}  ← 复制保存，下次接力只要这一串")
    print(
        f"📋 实验建议: {run_dir.resolve()}/cycle_1/experimental_recommendations.md\n"
        f"   做完湿实验后回来：\n"
        f"   python -m deepseek_robin_lite.cli cycle --continue-from {run_id or run_dir.resolve()} --data D1.csv"
    )
    return run_dir


def run_next_cycle(
    previous_run_dir: Path | str,
    new_data_paths: list[str],
    settings: DeepSeekSettings | None = None,
    *,
    config_overrides: dict[str, Any] | None = None,
    output_base_dir: str | Path = "robin_output",
) -> Path:
    """Start the next cycle in an existing run_dir, fed with new wet experimental data.

    ``previous_run_dir`` 可以是路径，也可以是 run_id（如 ``dryamd-K9Q2X8``）。
    """

    run_dir = resolve_run_dir_or_id(str(previous_run_dir), output_base_dir)
    if not run_dir.exists():
        raise SystemExit(f"previous_run_dir 不存在: {run_dir}")

    configure_deepseek_network()
    load_dotenv_if_available()
    settings = settings or DeepSeekSettings()
    client = make_client(settings)

    # Reuse the run-level metrics file (累计).
    reset_metrics(run_dir / "run_metrics.json")
    _install_metrics_flush_hooks()  # v2.1.4: atexit-only
    from deepseek_robin_lite.debug_log import attach_run_dir, log_info  # noqa: PLC0415
    log_path = attach_run_dir(run_dir)
    log_info(f"run_next_cycle: continuing in {run_dir}")
    print(f"📝 Debug log: {log_path}")

    # 推断 cycle index
    cycle_dirs = sorted(run_dir.glob("cycle_*"), key=lambda p: int(p.name.split("_")[1]))
    if not cycle_dirs:
        raise SystemExit(f"在 {run_dir} 里找不到任何 cycle_N 目录，先用 run_robin_lite 起 Cycle 1")
    last_cycle_index = int(cycle_dirs[-1].name.split("_")[1])
    new_cycle_index = last_cycle_index + 1

    # 复读之前 cycle 的元信息，重建 config
    config = _rebuild_config_from_provenance(run_dir, new_data_paths, config_overrides or {})
    config.current_cycle_index = new_cycle_index

    # 跨 cycle 反思上下文
    config.previous_cycles_context = _build_previous_cycles_context(run_dir, cycle_dirs)

    checkpoint = StageCheckpoint(run_dir / config.stage_checkpoint_filename)

    try:
        _run_one_cycle(
            config=config,
            settings=settings,
            client=client,
            run_dir=run_dir,
            cycle_index=new_cycle_index,
            checkpoint=checkpoint,
        )
    except BaseException as exc:  # noqa: BLE001 v2.1.3 cycle-level safety net
        _mark_cycle_failed(run_dir, new_cycle_index, exc)
        if not isinstance(exc, Exception):
            raise

    _write_global_integrated_report(run_dir, config, settings, client, checkpoint)
    _write_run_readme(run_dir, config, settings, last_cycle_index=new_cycle_index)
    _write_metrics_summary(run_dir)
    # 更新索引 last_cycle
    run_id = read_run_id(run_dir)
    if run_id:
        update_runs_index(run_dir.parent, run_id, last_cycle=new_cycle_index)
    print(f"Finished Cycle {new_cycle_index}. Output directory: {run_dir}")
    if run_id:
        print(f"📋 RUN ID: {run_id}")
    print(
        f"📋 实验建议: {run_dir}/cycle_{new_cycle_index}/experimental_recommendations.md"
    )
    return run_dir


# ---------------------------------------------------------------------------
# Single-cycle pipeline
# ---------------------------------------------------------------------------


def _run_one_cycle(
    *,
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client,
    run_dir: Path,
    cycle_index: int,
    checkpoint: "StageCheckpoint",
) -> None:
    """运行一个 cycle 的完整流程：数据 → (跨cycle反思) → Round 1 → 闭环 → Round 2 → 推荐."""

    cycle_key = f"cycle_{cycle_index}"
    cycle_dir = run_dir / cycle_key
    cycle_dir.mkdir(exist_ok=True)
    # 子目录骨架
    for sub in ["prompts", "literature_strategy", "analyses",
                "candidate_hypotheses", "assay_hypotheses", "rankings"]:
        (cycle_dir / sub).mkdir(exist_ok=True)

    print(f"\n========== Cycle {cycle_index} ==========")
    # ---- 数据 (D_{cycle_index - 1})
    print("Running local data analysis...")
    analyze_data_files(config, cycle_dir)
    checkpoint.mark(f"{cycle_key}.data_analysis")

    evidence_store = build_evidence_store(config, cycle_dir) if config.use_local_evidence else None

    # ---- 跨 cycle 反思 (only cycle >= 2)
    if cycle_index >= 2 and config.previous_cycles_context.strip():
        print("Running cross-cycle reflection...")
        new_data_summary = config.data_analysis_context or "[no new experimental data]"
        reflection_prompt = cross_cycle_reflection_prompt(
            config,
            previous_cycles_summary=config.previous_cycles_context,
            new_data_summary=new_data_summary,
            cycle_index=cycle_index,
        )
        write_text(cycle_dir / "prompts" / "cross_cycle_reflection.md", reflection_prompt)
        try:
            reflection = call_deepseek(
                client, settings, reflection_prompt, long_response=True,
                dry_run_response=f"# Dry-run cross-cycle reflection placeholder for Cycle {cycle_index}\n",
            )
        except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
            reflection = f"# Cross-cycle reflection unavailable\n\nDeepSeek failed: {exc}\n"
        write_text(cycle_dir / "cross_cycle_reflection.md", reflection)
        # 把反思写入 config，下游 prompt 自动接住
        config.experimental_feedback_context = (
            config.experimental_feedback_context
            + "\n\n=== Cross-cycle reflection ===\n"
            + reflection
        ).strip()
        checkpoint.mark(f"{cycle_key}.cross_cycle_reflection")

    # ---- Round 1
    print("Running research framing...")
    framing = generate_research_framing(config, settings, client, cycle_dir, evidence_store)
    checkpoint.mark(f"{cycle_key}.research_framing")

    print("Running grounded literature review...")
    literature_result = generate_literature_reviews(config, settings, client, cycle_dir, evidence_store)
    literature_strategy = str(literature_result["query_plan"])
    checkpoint.mark(f"{cycle_key}.literature")

    print("Running mechanistic map...")
    mechanistic_map = generate_mechanistic_map(config, settings, client, cycle_dir, evidence_store)
    checkpoint.mark(f"{cycle_key}.mechanistic_map")

    print("Running candidate generation (Round 1)...")
    candidate_result = generate_candidates(config, settings, client, cycle_dir, evidence_store)
    candidate_items = candidate_result["items"]
    candidate_summary_round1 = str(candidate_result["summary"])
    candidate_context = "\n\n".join(
        [candidate_summary_round1, str(candidate_result["details"])]
    )
    write_text(
        cycle_dir / "therapeutic_candidates_summary.txt",
        _render_robin_candidate_summary(candidate_items),
    )
    checkpoint.mark(f"{cycle_key}.round_1.candidates")

    print("Running candidate Falcon deep reports (Round 1)...")
    falcon_candidate_audit = write_candidate_deep_reports(
        config, settings, client, cycle_dir, candidate_items,
        checkpoint=checkpoint,
        checkpoint_prefix=f"{cycle_key}.round_1.falcon_candidates",
    )
    write_text(
        cycle_dir / "therapeutic_candidate_literature_reviews" / "audit.json",
        json.dumps(falcon_candidate_audit, indent=2, sort_keys=True),
    )
    checkpoint.mark(f"{cycle_key}.round_1.falcon_candidates")

    print("Running candidate ranking (Round 1)...")
    candidate_rankings = rank_candidates(
        config, settings, client, cycle_dir, candidate_items, evidence_store
    )
    checkpoint.mark(f"{cycle_key}.round_1.candidate_ranking")

    print("Running assay generation (Round 1)...")
    assay_result = generate_assays(
        config, settings, client, cycle_dir, candidate_context, evidence_store
    )
    assay_items = assay_result["items"]
    assay_summary_round1 = str(assay_result["summary"])
    assay_context = "\n\n".join([assay_summary_round1, str(assay_result["details"])])
    checkpoint.mark(f"{cycle_key}.round_1.assays")

    print("Running assay Falcon deep reports (Round 1)...")
    falcon_assay_audit = write_assay_deep_reports(
        config, settings, client, cycle_dir, assay_items,
        checkpoint=checkpoint,
        checkpoint_prefix=f"{cycle_key}.round_1.falcon_assays",
    )
    write_text(
        cycle_dir / "experimental_assay_literature_reviews" / "audit.json",
        json.dumps(falcon_assay_audit, indent=2, sort_keys=True),
    )
    write_text(
        cycle_dir / "experimental_assay_summary.txt",
        _render_robin_assay_summary(assay_items),
    )
    checkpoint.mark(f"{cycle_key}.round_1.falcon_assays")

    print("Running assay ranking (Round 1)...")
    assay_rankings = rank_assays(
        config, settings, client, cycle_dir, assay_items, evidence_store
    )
    checkpoint.mark(f"{cycle_key}.round_1.assay_ranking")

    # ---- closed_loop（小反思）
    print("Running closed-loop experimental feedback update...")
    experimental_feedback = generate_experimental_feedback(
        config, settings, client, cycle_dir,
        framing=framing,
        mechanistic_map=mechanistic_map,
        candidates=candidate_context,
        candidate_rankings=candidate_rankings,
        assays=assay_context,
        assay_rankings=assay_rankings,
        evidence_store=evidence_store,
    )
    checkpoint.mark(f"{cycle_key}.closed_loop")

    # ---- Round 2 (_experimental)
    round_2_should_run = (
        config.round_2_enabled
        and config.closed_loop_update
        and bool(config.data_analysis_context.strip() or cycle_index == 1)
    )
    round_2_candidate_rankings = ""
    round_2_assay_rankings = ""
    round_2_candidate_context = ""
    round_2_assay_context = ""
    round_2_candidate_items: list[dict[str, str]] = []
    round_2_assay_items: list[dict[str, str]] = []

    if round_2_should_run:
        suffix = config.round_2_suffix
        config.experimental_feedback_context = experimental_feedback

        print("Running candidate generation (Round 2)...")
        round2_candidate_prompt = closed_loop_candidate_prompt(
            config, experimental_feedback, candidate_summary_round1
        )
        round2_candidate_result = generate_candidates(
            config, settings, client, cycle_dir, evidence_store,
            suffix=suffix, prompt_override=round2_candidate_prompt,
        )
        round_2_candidate_items = round2_candidate_result["items"]
        round_2_candidate_context = "\n\n".join(
            [str(round2_candidate_result["summary"]), str(round2_candidate_result["details"])]
        )
        write_text(
            cycle_dir / "therapeutic_candidates_summary_experimental.txt",
            _render_robin_candidate_summary(round_2_candidate_items),
        )
        checkpoint.mark(f"{cycle_key}.round_2.candidates")

        print("Running candidate Falcon deep reports (Round 2)...")
        write_candidate_deep_reports(
            config, settings, client, cycle_dir, round_2_candidate_items,
            output_dir_name="therapeutic_candidate_detailed_hypotheses_experimental",
            literature_dir_name="therapeutic_candidate_literature_reviews_experimental",
            checkpoint=checkpoint,
            checkpoint_prefix=f"{cycle_key}.round_2.falcon_candidates",
        )
        checkpoint.mark(f"{cycle_key}.round_2.falcon_candidates")

        print("Running candidate ranking (Round 2)...")
        round_2_candidate_rankings = rank_candidates(
            config, settings, client, cycle_dir, round_2_candidate_items, evidence_store,
            suffix=suffix,
        )
        checkpoint.mark(f"{cycle_key}.round_2.candidate_ranking")

        print("Running assay generation (Round 2)...")
        round2_assay_prompt = closed_loop_assay_prompt(
            config, experimental_feedback, round_2_candidate_context, assay_summary_round1
        )
        round2_assay_result = generate_assays(
            config, settings, client, cycle_dir, round_2_candidate_context, evidence_store,
            suffix=suffix, prompt_override=round2_assay_prompt,
        )
        round_2_assay_items = round2_assay_result["items"]
        round_2_assay_context = "\n\n".join(
            [str(round2_assay_result["summary"]), str(round2_assay_result["details"])]
        )
        write_text(
            cycle_dir / "experimental_assay_summary_experimental.txt",
            _render_robin_assay_summary(round_2_assay_items),
        )
        checkpoint.mark(f"{cycle_key}.round_2.assays")

        print("Running assay Falcon deep reports (Round 2)...")
        write_assay_deep_reports(
            config, settings, client, cycle_dir, round_2_assay_items,
            output_dir_name="experimental_assay_detailed_hypotheses_experimental",
            literature_dir_name="experimental_assay_literature_reviews_experimental",
            checkpoint=checkpoint,
            checkpoint_prefix=f"{cycle_key}.round_2.falcon_assays",
        )
        checkpoint.mark(f"{cycle_key}.round_2.falcon_assays")

        print("Running assay ranking (Round 2)...")
        round_2_assay_rankings = rank_assays(
            config, settings, client, cycle_dir, round_2_assay_items, evidence_store,
            suffix=suffix,
        )
        checkpoint.mark(f"{cycle_key}.round_2.assay_ranking")

    # ---- 实验建议（Cycle 出口）
    print("Generating experimental recommendations for next cycle...")
    final_candidates = round_2_candidate_items or candidate_items
    final_assays = round_2_assay_items or assay_items
    rec_prompt = experimental_recommendations_prompt(
        config,
        cycle_index=cycle_index,
        ranked_candidates_summary=_render_robin_candidate_summary(final_candidates),
        ranked_assays_summary=_render_robin_assay_summary(final_assays),
        closed_loop_feedback=experimental_feedback,
    )
    write_text(cycle_dir / "prompts" / "experimental_recommendations.md", rec_prompt)
    try:
        rec_text = call_deepseek(
            client, settings, rec_prompt, long_response=True,
            dry_run_response=f"# Dry-run experimental recommendations for Cycle {cycle_index}\n",
        )
    except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
        rec_text = f"# Experimental recommendations unavailable\n\nDeepSeek failed: {exc}\n"
    write_text(cycle_dir / "experimental_recommendations.md", rec_text)
    checkpoint.mark(f"{cycle_key}.experimental_recommendations")

    # ---- Cycle 内部 summary
    cycle_summary = _render_cycle_summary(
        cycle_index=cycle_index,
        candidate_items=candidate_items,
        round_2_candidate_items=round_2_candidate_items,
        assay_items=assay_items,
        round_2_assay_items=round_2_assay_items,
        experimental_feedback=experimental_feedback,
    )
    write_text(cycle_dir / f"cycle_{cycle_index}_summary.md", cycle_summary)
    checkpoint.mark(f"{cycle_key}.summary")

    # ---- 双轨：把 cycle_dir 内容快照到顶层
    _sync_top_level_snapshot(run_dir, cycle_dir)


# ---------------------------------------------------------------------------
# Cross-cycle context + top-level snapshot
# ---------------------------------------------------------------------------


def _build_previous_cycles_context(run_dir: Path, cycle_dirs: list[Path]) -> str:
    """收集所有 previous cycles 的 closed_loop 反馈 + 顶级候选名单 → 给 cross_cycle prompt."""

    chunks: list[str] = []
    for cycle_dir in cycle_dirs:
        idx = cycle_dir.name.split("_")[1]
        feedback_path = cycle_dir / "closed_loop" / "experimental_feedback_update.md"
        ranked_csv = cycle_dir / "ranked_therapeutic_candidates_experimental.csv"
        if not ranked_csv.exists():
            ranked_csv = cycle_dir / "ranked_therapeutic_candidates.csv"

        chunks.append(f"\n## Cycle {idx}")
        if feedback_path.exists():
            text = feedback_path.read_text(encoding="utf-8")
            # 截断太长的 feedback
            chunks.append("### 闭环反馈\n\n" + text[:8000])
        if ranked_csv.exists():
            chunks.append("### 顶级候选（Round 2 排名）\n\n```csv\n" + ranked_csv.read_text(encoding="utf-8")[:4000] + "\n```")
    return "\n".join(chunks).strip()


# 顶层快照需要复制的"Robin schema 对齐"项
_TOP_LEVEL_SNAPSHOT_FILES = [
    "ranked_therapeutic_candidates.csv",
    "ranked_therapeutic_candidates_experimental.csv",
    "therapeutic_candidate_ranking_results.csv",
    "therapeutic_candidate_ranking_results_experimental.csv",
    "experimental_assay_ranking_results.csv",
    "experimental_assay_ranking_results_experimental.csv",
    "therapeutic_candidates_summary.txt",
    "therapeutic_candidates_summary_experimental.txt",
    "experimental_assay_summary.txt",
    "experimental_assay_summary_experimental.txt",
    "experimental_recommendations.md",
]
_TOP_LEVEL_SNAPSHOT_DIRS = [
    "therapeutic_candidate_detailed_hypotheses",
    "therapeutic_candidate_detailed_hypotheses_experimental",
    "therapeutic_candidate_literature_reviews",
    "therapeutic_candidate_literature_reviews_experimental",
    "experimental_assay_detailed_hypotheses",
    "experimental_assay_detailed_hypotheses_experimental",
    "experimental_assay_literature_reviews",
    "experimental_assay_literature_reviews_experimental",
    "candidate_hypotheses",
    "candidate_hypotheses_experimental",
    "assay_hypotheses",
    "assay_hypotheses_experimental",
    "data_analysis",
    "closed_loop",
    "literature_strategy",
    "analyses",
    "evidence",
    "rankings",
]


def _sync_top_level_snapshot(run_dir: Path, latest_cycle_dir: Path) -> None:
    """把最新 cycle_N/ 的 Robin-schema 文件复制到顶层（双轨模式）。

    顶层永远反映最后一个 cycle 的产出，跟 v2.0 / Robin reference 100% 对齐。
    每个 cycle 的完整历史保留在 cycle_N/ 子目录里。
    """

    for fname in _TOP_LEVEL_SNAPSHOT_FILES:
        src = latest_cycle_dir / fname
        dst = run_dir / fname
        if src.exists():
            shutil.copy2(src, dst)

    for dname in _TOP_LEVEL_SNAPSHOT_DIRS:
        src = latest_cycle_dir / dname
        dst = run_dir / dname
        if src.exists() and src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)


def _rebuild_config_from_provenance(
    run_dir: Path,
    new_data_paths: list[str],
    overrides: dict[str, Any],
) -> RobinLiteConfiguration:
    """从已有 run_dir 的 README + 第一个 cycle 的输入文件，重建配置。"""

    # 优先从 README.md 推断；再不行从 cycle_1/data_analysis 取
    provenance_path = run_dir / "run_provenance.json"
    if not provenance_path.exists():
        raise SystemExit(f"在 {run_dir} 找不到 run_provenance.json，无法 resume")
    provenance = json.loads(provenance_path.read_text(encoding="utf-8"))

    # README 里写了 question_goal 等
    readme = run_dir / "README.md"
    question_goal = overrides.get("question_goal", "(continued from previous run)")
    disease = overrides.get("disease_name", "")
    candidate_goal = overrides.get("candidate_generation_goal", "")
    if readme.exists():
        text = readme.read_text(encoding="utf-8")
        for line in text.splitlines():
            if "科学目标:" in line and "question_goal" not in overrides:
                question_goal = line.split(":", 1)[1].strip()
            elif "疾病/系统名:" in line and "disease_name" not in overrides:
                disease = line.split(":", 1)[1].strip().replace("[未单独指定]", "")

    config = RobinLiteConfiguration(
        question_goal=question_goal,
        disease_name=disease,
        candidate_generation_goal=candidate_goal,
        data_file_paths=new_data_paths,
        output_base_dir=str(run_dir.parent),
        output_label=run_dir.name.rsplit("_", 2)[0],
        literature_email=provenance.get("literature_email", ""),
        literature_round1_limit=provenance.get("literature_round1_limit", 50),
        literature_round2_topk=provenance.get("literature_round2_topk", 8),
        falcon_subqueries=provenance.get("falcon_subqueries", 5),
        ranking_pair_count=provenance.get("ranking_pair_count", 200),
        round_2_enabled=provenance.get("round_2_enabled", True),
    )
    for key, val in overrides.items():
        if hasattr(config, key):
            setattr(config, key, val)
    return config


# ---------------------------------------------------------------------------
# Cycle summary + global integrated report
# ---------------------------------------------------------------------------


def _render_cycle_summary(
    *,
    cycle_index: int,
    candidate_items: list[dict[str, str]],
    round_2_candidate_items: list[dict[str, str]],
    assay_items: list[dict[str, str]],
    round_2_assay_items: list[dict[str, str]],
    experimental_feedback: str,
) -> str:
    lines = [f"# Cycle {cycle_index} Summary", ""]
    lines.append("## Round 1 候选")
    for i, c in enumerate(candidate_items[:10], 1):
        lines.append(f"{i}. **{c.get('candidate', '')}** — {c.get('hypothesis', '')}")
    if round_2_candidate_items:
        lines.append("")
        lines.append("## Round 2 候选（闭环后）")
        for i, c in enumerate(round_2_candidate_items[:10], 1):
            lines.append(f"{i}. **{c.get('candidate', '')}** — {c.get('hypothesis', '')}")
    lines.append("")
    lines.append("## Round 1 顶级实验")
    for i, a in enumerate(assay_items[:5], 1):
        lines.append(f"{i}. **{a.get('strategy_name', '')}** — {a.get('hypothesis_tested', '')}")
    if round_2_assay_items:
        lines.append("")
        lines.append("## Round 2 顶级实验")
        for i, a in enumerate(round_2_assay_items[:5], 1):
            lines.append(f"{i}. **{a.get('strategy_name', '')}** — {a.get('hypothesis_tested', '')}")
    lines.append("")
    lines.append("## 闭环反馈摘录")
    lines.append(experimental_feedback[:3000])
    lines.append("")
    lines.append(f"## 下一步")
    lines.append(f"完整的「下一波湿实验建议」见 `experimental_recommendations.md`。")
    return "\n".join(lines)


def _write_global_integrated_report(
    run_dir: Path,
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client,
    checkpoint: "StageCheckpoint",
) -> None:
    """跨所有 cycle 的最终整合报告。如果只有 1 个 cycle，就是当前 cycle 的整合。"""

    cycle_dirs = sorted(run_dir.glob("cycle_*"), key=lambda p: int(p.name.split("_")[1]))
    if not cycle_dirs:
        return

    # 把所有 cycle 的 summary 拼成一份 context
    all_summaries: list[str] = []
    last_feedback = ""
    last_cycle_index = 0
    for cycle_dir in cycle_dirs:
        idx = int(cycle_dir.name.split("_")[1])
        last_cycle_index = max(last_cycle_index, idx)
        summary_path = cycle_dir / f"cycle_{idx}_summary.md"
        if summary_path.exists():
            all_summaries.append(f"\n# Cycle {idx} 摘要\n\n" + summary_path.read_text(encoding="utf-8"))
        fb_path = cycle_dir / "closed_loop" / "experimental_feedback_update.md"
        if fb_path.exists():
            last_feedback = fb_path.read_text(encoding="utf-8")

    # 用最后 cycle 的 candidate / assay 做整合
    last_cycle = cycle_dirs[-1]
    candidates_block = ""
    ranked_csv = last_cycle / "ranked_therapeutic_candidates_experimental.csv"
    if not ranked_csv.exists():
        ranked_csv = last_cycle / "ranked_therapeutic_candidates.csv"
    if ranked_csv.exists():
        candidates_block = ranked_csv.read_text(encoding="utf-8")[:6000]

    framing_text = ""
    framing_path = last_cycle / "analyses" / "research_framing.md"
    if framing_path.exists():
        framing_text = framing_path.read_text(encoding="utf-8")[:4000]
    mech_text = ""
    mech_path = last_cycle / "analyses" / "mechanistic_map.md"
    if mech_path.exists():
        mech_text = mech_path.read_text(encoding="utf-8")[:4000]
    lit_strategy = ""
    lit_path = last_cycle / "literature_strategy" / "query_plan.md"
    if lit_path.exists():
        lit_strategy = lit_path.read_text(encoding="utf-8")[:3000]

    prompt = integrated_report_prompt(
        config,
        framing=framing_text,
        literature_strategy=lit_strategy,
        mechanistic_map=mech_text,
        candidates=f"# Cross-cycle summaries:\n{''.join(all_summaries)}\n\n# 最后 cycle 排名:\n```csv\n{candidates_block}\n```",
        rankings=candidates_block,
        assays="",
        candidate_rankings=candidates_block,
        assay_rankings="",
        experimental_feedback=last_feedback,
    )
    write_text(run_dir / "prompts_integrated_report.md", prompt)
    try:
        report = call_deepseek(client, settings, prompt, long_response=True)
    except Exception as exc:  # noqa: BLE001 v2.1.3 wider net
        report = (
            f"# ROBIN_LITE_FULL_REPORT (DeepSeek failure)\n\n"
            f"跨 cycle 整合调用失败: {exc}\n\n"
            f"已完成 {last_cycle_index} 个 cycle，各自的 `cycle_N/cycle_N_summary.md` 可独立查看。\n"
        )
    write_text(run_dir / "ROBIN_LITE_FULL_REPORT.md", report)
    checkpoint.mark("integrated_report")


# ---------------------------------------------------------------------------
# Provenance, checkpoints, and run metadata
# ---------------------------------------------------------------------------


class StageCheckpoint:
    """Append-only JSON checkpoint, supports nested cycle.round names."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                self.state = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self.state = {}
        else:
            self.state = {}
            path.write_text("{}", encoding="utf-8")

    def mark(self, stage: str) -> None:
        self.state[stage] = datetime.now(timezone.utc).isoformat()
        self.path.write_text(
            json.dumps(self.state, indent=2, sort_keys=True), encoding="utf-8"
        )

    def is_done(self, stage: str) -> bool:
        return stage in self.state


def _dependency_versions() -> dict[str, str]:
    packages = ["openai", "httpx", "pandas", "choix", "rank_bm25", "pysbd", "scipy", "json_repair"]
    versions: dict[str, str] = {}
    try:
        from importlib.metadata import PackageNotFoundError, version
    except ImportError:  # pragma: no cover
        return versions
    for package in packages:
        try:
            versions[package] = version(package)
        except PackageNotFoundError:
            versions[package] = ""
    return versions


def _write_provenance(
    run_dir: Path,
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
) -> None:
    run_id = read_run_id(run_dir) or ""
    provenance: dict[str, Any] = {
        "run_id": run_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "python": sys.version,
        "platform": platform.platform(),
        "model": settings.model,
        "base_url": settings.base_url,
        "seed": settings.seed,
        "max_tokens": settings.max_tokens,
        "temperature": settings.temperature,
        "literature_email": config.literature_email,
        "literature_round1_limit": config.literature_round1_limit,
        "literature_round2_topk": config.literature_round2_topk,
        "falcon_subqueries": config.falcon_subqueries,
        "ranking_pair_count": config.ranking_pair_count,
        "round_2_enabled": config.round_2_enabled,
        "dependencies": _dependency_versions(),
    }
    write_text(
        run_dir / "run_provenance.json",
        json.dumps(provenance, indent=2, sort_keys=True),
    )


def _write_metrics_summary(run_dir: Path) -> None:
    snapshot = get_metrics_snapshot()
    write_text(
        run_dir / "run_metrics_summary.md",
        "\n".join(
            [
                "# DeepSeek call metrics",
                "",
                f"- DeepSeek calls: {snapshot['calls']}",
                f"- Cache hits: {snapshot['cache_hits']}",
                f"- Retries: {snapshot['retries']}",
                f"- Failures: {snapshot['failures']}",
                f"- Prompt tokens: {snapshot['prompt_tokens']}",
                f"- Completion tokens: {snapshot['completion_tokens']}",
                f"- Total tokens: {snapshot['total_tokens']}",
                "",
                "See `run_metrics.json` for per-model breakdown.",
            ]
        ),
    )


def _render_robin_candidate_summary(candidates: list[dict[str, str]]) -> str:
    blocks: list[str] = []
    for index, candidate in enumerate(candidates, start=1):
        blocks.append(
            "\n".join(
                [
                    f"Therapeutic Candidate {index}:",
                    f"Candidate: {candidate.get('candidate', '')}",
                    f"Hypothesis: {candidate.get('hypothesis', '')}",
                    f"Reasoning: {candidate.get('reasoning', '')}",
                ]
            )
        )
    return "\n\n".join(blocks) + "\n"


def _render_robin_assay_summary(assays: list[dict[str, str]]) -> str:
    blocks: list[str] = []
    for index, assay in enumerate(assays, start=1):
        blocks.append(
            "\n".join(
                [
                    f"Assay Candidate {index}:",
                    f"Strategy: {assay.get('strategy_name', '')}",
                    f"Reasoning: {assay.get('reasoning', '')}",
                ]
            )
        )
    return "\n\n".join(blocks) + "\n"


def _write_run_readme(
    run_dir: Path,
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    *,
    last_cycle_index: int,
) -> None:
    run_id = read_run_id(run_dir) or "(no RUN_ID file)"
    write_text(
        run_dir / "README.md",
        "\n".join(
            [
                "# DeepSeek Robin-lite 运行结果 (v2.1.1)",
                "",
                f"## 🔑 RUN ID: `{run_id}`",
                "",
                f"复制保存这串 ID。下次接力跑 cycle 只要：",
                f"```bash",
                f"python -m deepseek_robin_lite.cli cycle --continue-from {run_id} --data D_new.csv",
                f"```",
                "",
                f"- 科学目标: {config.question_goal}",
                f"- 疾病/系统名: {config.disease_name or '[未单独指定]'}",
                f"- 模型: {settings.model}",
                f"- 当前最后 cycle: **{last_cycle_index}**",
                f"- Dry run: {settings.dry_run}",
                "",
                f"## 继续下一个 cycle",
                "",
                "做完一波湿实验后：",
                "",
                "```bash",
                f"python -m deepseek_robin_lite.cli cycle \\",
                f"  --continue-from {run_dir} \\",
                f"  --data /path/to/new_experiment.csv",
                "```",
                "",
                "## 输出结构",
                "",
                "- `cycle_1/`, `cycle_2/`, ... — 每个 cycle 的完整产物（演化历史）",
                "- 顶层 `candidate_hypotheses/`、`ranked_therapeutic_candidates.csv` 等 — 指向**最后一个 cycle** 的产物（向后兼容 v2.0 / Robin reference）",
                "- `cycle_N/experimental_recommendations.md` — 该 cycle 结束时给研究员的「下一批湿实验建议」",
                "- `cycle_N/cross_cycle_reflection.md` — Cycle 2+ 才有：跨 cycle 综合反思",
                "- `cycle_N/cycle_N_summary.md` — 本 cycle 的紧凑摘要",
                "- `ROBIN_LITE_FULL_REPORT.md` — 跨所有 cycle 的最终整合",
                "- `stage_done.json` — 嵌套阶段 checkpoint (`cycle_1.round_1.candidates` 等)",
                "- `run_metrics.json` / `run_metrics_summary.md` — token usage 累计",
                "- `run_provenance.json` — 模型/seed/依赖版本",
            ]
        ),
    )
