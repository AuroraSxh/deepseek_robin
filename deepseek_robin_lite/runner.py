"""Run and resume Robin cycles with Qoder or an explicitly supplied model connection."""

from __future__ import annotations

import filecmp
import hashlib
import re
import shlex
import json
import platform
import shutil
import sys
import tempfile
import traceback
from contextlib import ExitStack, contextmanager, suppress
from copy import deepcopy
from dataclasses import asdict, replace
from threading import Lock
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from filelock import FileLock

from deepseek_robin_lite import __version__
from deepseek_robin_lite.citation_audit import audit_downstream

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
from deepseek_robin_lite.connections import CodeBuddyConnection, ModelConnection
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
    reasoning_effort,
    reset_metrics,
)
from deepseek_robin_lite.prompts import (
    closed_loop_assay_prompt,
    closed_loop_candidate_prompt,
    cross_cycle_reflection_prompt,
    experimental_recommendations_prompt,
    integrated_report_prompt,
)
from deepseek_robin_lite.qoder import MODELS
from deepseek_robin_lite.utils import (
    make_run_dir,
    read_run_id,
    resolve_run_dir_or_id,
    update_runs_index,
    write_text,
)


_RUN_LOCK = Lock()  # Metrics and debug logging are process-wide.
_RUNTIME_FIELDS = {
    "current_cycle_index", "previous_cycles_context", "evidence_context", "literature_source_context",
    "literature_review_context", "data_analysis_context", "experimental_feedback_context",
}
_SETTING_FIELDS = {"max_tokens", "max_concurrent_requests", "seed", "cache_enabled", "dry_run", "model"}


def _provider_fields(settings: DeepSeekSettings) -> dict:
    if settings.connection is None:
        return {"provider": "qoder", "effort": reasoning_effort(settings)}
    # The fingerprint identifies the service and model, independent of credential rotation.
    provider = "workbuddy_cli" if isinstance(settings.connection, CodeBuddyConnection) else "external"
    return {"provider": provider, "endpoint_id": settings.connection.fingerprint, "effort": None}


def is_compatible_manifest(manifest: dict) -> bool:
    version = manifest.get("version")
    provider = manifest.get("provider")
    if provider == "qoder":
        return version in (__version__, "2.3.1", "2.3.0")
    if provider == "external":
        return version in (__version__, "2.3.1")
    return provider == "workbuddy_cli" and version == __version__


def _manifest(config: RobinLiteConfiguration, settings: DeepSeekSettings) -> dict:
    inputs = []
    for field in ("supplemental_file_paths", "evidence_file_paths", "data_file_paths"):
        paths = list(dict.fromkeys(str(Path(p).expanduser().resolve()) for p in getattr(config, field)))
        setattr(config, field, paths)
        for path in paths:
            source = Path(path)
            if (".runtime" in source.parts or source.name.startswith(".env")
                    or source.name.lower() in {"model-keys.json", "qoder_models_api_keys_for_codex.txt", "api_keys.rtf"}
                    or source.suffix.lower() in {".key", ".pem"}):
                raise ValueError("Credential files cannot be used as evidence or input")
            if not source.is_file():
                raise FileNotFoundError(f"Missing {field}: {path}")
            digest = hashlib.sha256()
            with source.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            inputs.append({"kind": field, "path": path, "bytes": source.stat().st_size,
                           "sha256": digest.hexdigest()})
    saved = {k: v for k, v in asdict(config).items() if k not in _RUNTIME_FIELDS}
    return {
        "version": __version__, **_provider_fields(settings),
        "cycle": config.current_cycle_index, "config": saved, "inputs": inputs,
        "settings": {k: getattr(settings, k) for k in sorted(_SETTING_FIELDS)},
    }


def run_robin_lite(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings | None = None,
    *,
    on_run_dir: Callable[[Path], None] | None = None,
) -> Path:
    """Start Cycle 1 without mutating the caller's configuration."""
    return _execute_cycle(deepcopy(config), deepcopy(settings or DeepSeekSettings()), on_run_dir=on_run_dir)


def run_next_cycle(
    previous_run_dir: Path | str,
    new_data_paths: list[str],
    settings: DeepSeekSettings | None = None,
    *,
    connection: ModelConnection | None = None,
    config_overrides: dict[str, Any] | None = None,
    settings_overrides: dict[str, Any] | None = None,
    output_base_dir: str | Path = "robin_output",
) -> Path:
    """Resume an interrupted cycle, or add data to a completed trusted local run."""
    run_dir = resolve_run_dir_or_id(str(previous_run_dir), output_base_dir)
    with FileLock(str(run_dir / ".cycle.lock"), timeout=0):
        cycles = _cycle_dirs(run_dir)
        if not cycles or not (cycles[-1] / "manifest.json").is_file():
            raise ValueError("缺少可复现的 manifest.json，旧版结果请保留并新建运行。")
        last = cycles[-1]
        manifest = json.loads((last / "manifest.json").read_text(encoding="utf-8"))
        status = json.loads((last / "status.json").read_text(encoding="utf-8"))
        if (not is_compatible_manifest(manifest)
                or manifest["cycle"] != len(cycles) or status["cycle"] != len(cycles)
                or status["status"] not in {"completed", "failed", "running"}):
            raise ValueError("Cycle history or version mismatch; start a new run")
        resume = status["status"] != "completed"
        saved = manifest["settings"]
        if settings is None:
            # No endpoint, key, cache path or arbitrary client options from a run directory.
            settings = DeepSeekSettings(connection=connection, **{k: saved[k] for k in _SETTING_FIELDS})
        elif connection is not None:
            raise ValueError("Supply the connection through settings or separately, not both")
        overrides = settings_overrides or {}
        if overrides.keys() - _SETTING_FIELDS:
            raise ValueError("Unsupported model setting override")
        # A saved run can constrain the destination, but never supply one.
        route = _provider_fields(settings)
        if any(record.get("provider", "qoder") != route["provider"]
               or record.get("endpoint_id") != route.get("endpoint_id")
               for record in (manifest, status)):
            raise ValueError("研究接入不匹配，请在网页恢复原服务地址和模型。")
        if status["model"] != saved["model"]:
            raise ValueError("研究记录与清单中的模型不一致。")
        if settings.connection is not None and (
            settings.connection.model != saved["model"] or overrides.get("model", saved["model"]) != saved["model"]
        ):
            raise ValueError("请使用原模型继续研究。")
        settings = replace(settings, **overrides)
        settings.validate()
        if settings.dry_run != saved["dry_run"] or status["dry_run"] != saved["dry_run"]:
            raise ValueError("Cannot mix dry-run and live cycles in the same run")
        config = RobinLiteConfiguration(**manifest["config"])
        changes = dict(config_overrides or {})
        if changes.keys() & (_RUNTIME_FIELDS | {"output_base_dir", "output_label", "data_file_paths",
                                                "stage_checkpoint_filename"}):
            raise ValueError("Unsupported configuration override")
        if "evidence_file_paths" in changes:
            changes["evidence_file_paths"] = config.evidence_file_paths + changes["evidence_file_paths"]
        config = replace(config, **changes)
        if resume:
            if not config.resume_existing:
                raise ValueError("Resume disabled; start a new run")
            if new_data_paths:
                raise ValueError("Retry a failed cycle without --data before starting another cycle")
        else:
            if not new_data_paths:
                raise ValueError("A completed run requires new data for the next cycle")
            config.data_file_paths = list(new_data_paths)
        index = len(cycles) if resume else len(cycles) + 1
        return _execute_cycle(config, settings, run_dir=run_dir, index=index,
                              previous_manifest=manifest if resume else None)


def _cycle_dirs(run_dir: Path) -> list[Path]:
    cycles = sorted((p for p in run_dir.iterdir() if p.is_dir() and re.fullmatch(r"cycle_[1-9]\d*", p.name)),
                    key=lambda p: int(p.name.split("_")[1]))
    if any(p.is_symlink() or p.name != f"cycle_{i}" for i, p in enumerate(cycles, 1)):
        raise ValueError("Invalid cycle sequence")
    return cycles


def _execute_cycle(config, settings, *, run_dir=None, index=1, previous_manifest=None, on_run_dir=None):
    for field in _RUNTIME_FIELDS - {"current_cycle_index"}:
        setattr(config, field, "")
    config.current_cycle_index = index
    config.validate()
    settings.validate()
    settings.cache_enabled = settings.cache_enabled and config.use_prompt_cache
    manifest = _manifest(config, settings)
    # Path-like options must compare identically before and after a JSON round trip.
    serialized = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True, default=str)
    if previous_manifest:
        expected = {**previous_manifest, "version": __version__}
        # 2.3.0 recorded max for MiniMax even though the bridge does not support it.
        if (previous_manifest["version"] == "2.3.0" and expected["provider"] == "qoder"
                and settings.model == MODELS["minimax"] and expected.get("effort") == "max"):
            expected["effort"] = None
        if expected != json.loads(serialized):
            raise ValueError("Inputs, model or configuration changed; start a new run instead of resuming")
    if not _RUN_LOCK.acquire(blocking=False):
        raise RuntimeError("Another Robin run is active in this process")
    try:
        with ExitStack() as resources:
            client = make_client(settings)
            if client is not None:
                resources.callback(client.close)
            new = run_dir is None
            if new:
                run_dir = make_run_dir(config.output_label, config.output_base_dir)
                resources.enter_context(FileLock(str(run_dir / ".cycle.lock"), timeout=0))
            from deepseek_robin_lite.debug_log import attach_run_dir, log_warning

            attach_run_dir(run_dir)
            reset_metrics(run_dir / "run_metrics.json", resume=not new)
            cycle = run_dir / f"cycle_{index}"
            cycle.mkdir(exist_ok=bool(previous_manifest))
            status = {"cycle": index, "dry_run": settings.dry_run, "model": settings.model}
            if settings.connection is not None:
                status.update(provider=manifest["provider"], endpoint_id=manifest["endpoint_id"])

            def mark(state: str) -> None:
                write_text(cycle / "status.json", json.dumps({**status, "status": state}, indent=2))

            write_text(cycle / "manifest.json", serialized)
            mark("running")
            try:
                if on_run_dir:
                    on_run_dir(run_dir)
                if index == 1:
                    _write_provenance(run_dir, config, settings)
                    write_agent_architecture(run_dir)
                config.previous_cycles_context = _build_previous_cycles_context(_cycle_dirs(run_dir)[:-1])
                checkpoint = StageCheckpoint(run_dir / config.stage_checkpoint_filename)
                _run_one_cycle(config=config, settings=settings, client=client, run_dir=run_dir,
                               cycle_index=index, checkpoint=checkpoint)
                _write_global_integrated_report(run_dir, config, settings, client, checkpoint)
                _write_metrics_summary(run_dir)
                run_id = read_run_id(run_dir)
                with _publish_snapshot(run_dir, cycle, index):
                    _write_run_readme(run_dir, config, settings, last_cycle_index=index)
                    (cycle / "cycle_failed.txt").unlink(missing_ok=True)
                    if run_id:
                        update_runs_index(run_dir.parent, run_id, disease_name=config.disease_name,
                                          question_goal=config.question_goal, last_cycle=index)
                    mark("completed")
            except BaseException as exc:
                mark("failed")
                # Source lines and exception messages can contain private inputs.
                where = "\n".join(f"{Path(f.filename).name}:{f.lineno} in {f.name}"
                                  for f in traceback.extract_tb(exc.__traceback__))
                failure = f"Cycle {index} failed: {type(exc).__name__}\n{where}\n"
                write_text(cycle / "cycle_failed.txt", failure)
                log_warning(failure, echo=False)
                _write_metrics_summary(run_dir)
                print(f"Cycle {index} failed. Outputs: {cycle}")
                raise
            print(f"Finished Cycle {index}. RUN ID: {run_id}. Output: {run_dir}")
            return run_dir
    finally:
        _RUN_LOCK.release()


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
        reflection = call_deepseek(
            client, settings, reflection_prompt, long_response=True,
            dry_run_response=f"# Dry-run cross-cycle reflection placeholder for Cycle {cycle_index}\n",
        )
        reflection = audit_downstream(reflection, cycle_dir, config, "cross_cycle_reflection")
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
    generate_literature_reviews(config, settings, client, cycle_dir, evidence_store)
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
    write_candidate_deep_reports(
        config, settings, client, cycle_dir, candidate_items,
        checkpoint=checkpoint,
        checkpoint_prefix=f"{cycle_key}.round_1.falcon_candidates",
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
    write_assay_deep_reports(
        config, settings, client, cycle_dir, assay_items,
        checkpoint=checkpoint,
        checkpoint_prefix=f"{cycle_key}.round_1.falcon_assays",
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
        and bool(config.data_analysis_context.strip())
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
    rec_prompt = experimental_recommendations_prompt(
        config,
        cycle_index=cycle_index,
        ranked_candidates_summary=round_2_candidate_rankings or candidate_rankings,
        ranked_assays_summary=round_2_assay_rankings or assay_rankings,
        closed_loop_feedback=experimental_feedback,
    )
    write_text(cycle_dir / "prompts" / "experimental_recommendations.md", rec_prompt)
    rec_text = call_deepseek(
        client, settings, rec_prompt, long_response=True,
        dry_run_response=f"# Dry-run experimental recommendations for Cycle {cycle_index}\n",
    )
    rec_text = audit_downstream(rec_text, cycle_dir, config, "experimental_recommendations")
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


def _ranking_text(cycle: Path, prefix: str, suffix: str) -> str:
    for tag in (suffix, ""):
        path = cycle / "rankings" / f"{prefix}{tag}_ranked.md"
        if path.exists():
            return path.read_text(encoding="utf-8")[:6000]
    return "[Ranking unavailable]"


def _build_previous_cycles_context(cycle_dirs: list[Path]) -> str:
    """Bound historical summaries and remove ambiguous cycle-local citation labels."""
    chunks = []
    for cycle in cycle_dirs:
        manifest = json.loads((cycle / "manifest.json").read_text(encoding="utf-8"))
        suffix = manifest["config"]["round_2_suffix"]
        feedback = cycle / "closed_loop" / "experimental_feedback_update.md"
        context = [f"## {cycle.name} (historical summary, not citable)",
                   _ranking_text(cycle, "candidate", suffix)[:2500],
                   _ranking_text(cycle, "assay", suffix)[:2000]]
        if feedback.is_file():
            context.append(feedback.read_text(encoding="utf-8")[:3500])
        chunks.append(re.sub(r"\[(?:Q\d+:)?P\d+\]", "[previous cycle]", "\n".join(context), flags=re.I))
    return "\n".join(chunks)[-16000:]


# 顶层快照需要复制的"Robin schema 对齐"项
_TOP_LEVEL_SNAPSHOT_FILES = [
    "ROBIN_LITE_FULL_REPORT.md",
    "prompts_integrated_report.md",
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


def _snapshot_files(cycle: Path) -> set[Path]:
    files = {cycle / name for name in _TOP_LEVEL_SNAPSHOT_FILES}
    for name in _TOP_LEVEL_SNAPSHOT_DIRS:
        files.update((cycle / name).rglob("*"))
    return {p.relative_to(cycle) for p in files if p.is_file()}


@contextmanager
def _publish_snapshot(run_dir: Path, cycle: Path, index: int):
    """Publish managed files only. Roll back on copy, README or index failure."""
    previous = run_dir / f"cycle_{index - 1}"
    old = _snapshot_files(previous) if index > 1 else set()
    new = _snapshot_files(cycle)
    with tempfile.TemporaryDirectory(dir=run_dir) as tmp, ExitStack() as undo:
        for rel in sorted(old | new | {Path("README.md")}):
            target = run_dir / rel
            if target.is_symlink() or any((run_dir / p).is_symlink() for p in rel.parents):
                raise ValueError(f"Refusing to follow a symlink in the snapshot: {rel}")
            if target.exists():
                if rel.name != "README.md" and (rel not in old or not filecmp.cmp(
                        target, previous / rel, shallow=False)):
                    raise FileExistsError(f"Move your local edits out of the snapshot before retrying: {rel}")
                backup = Path(tmp) / rel
                backup.parent.mkdir(parents=True, exist_ok=True)
                target.replace(backup)
                undo.callback(backup.replace, target)
            else:
                undo.callback(target.unlink, missing_ok=True)
            if rel in new:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cycle / rel, target)
        yield
        undo.pop_all()
    # Remove only empty, obsolete directories; preserve additional user files.
    for parent in sorted({p for f in old - new for p in f.parents if p.parts}, reverse=True):
        with suppress(OSError):
            (run_dir / parent).rmdir()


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
    lines.append("## Round 1 实验（生成顺序）")
    for i, a in enumerate(assay_items[:5], 1):
        lines.append(f"{i}. **{a.get('strategy_name', '')}** — {a.get('hypothesis_tested', '')}")
    if round_2_assay_items:
        lines.append("")
        lines.append("## Round 2 实验（生成顺序）")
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
    cycle = run_dir / f"cycle_{config.current_cycle_index}"
    def read(relative: str, limit: int = 4000) -> str:
        path = cycle / relative
        return path.read_text(encoding="utf-8")[:limit] if path.is_file() else ""

    prompt = integrated_report_prompt(
        config,
        framing=read("analyses/research_framing.md"),
        literature_strategy=read("literature_strategy/query_plan.md", 3000),
        mechanistic_map=read("analyses/mechanistic_map.md"),
        candidates=read(f"{cycle.name}_summary.md", 6000),
        rankings=config.previous_cycles_context or "[No previous cycles]",
        assays=read("experimental_assay_summary_experimental.txt") or read("experimental_assay_summary.txt"),
        candidate_rankings=_ranking_text(cycle, "candidate", config.round_2_suffix),
        assay_rankings=_ranking_text(cycle, "assay", config.round_2_suffix),
        experimental_feedback=read("closed_loop/experimental_feedback_update.md", 6000),
    )
    write_text(cycle / "prompts_integrated_report.md", prompt)
    report = call_deepseek(client, settings, prompt, long_response=True,
                           dry_run_response="# DRY RUN: no model or literature results")
    report = audit_downstream(report, cycle, config, "integrated_report")
    audit_path = "literature_strategy/citation_audit/integrated_report.json"
    audit = json.loads((cycle / audit_path).read_text(encoding="utf-8"))
    cited = {item["label"] for item in audit["citations"]}
    notes = [f"## Citation audit ({cycle.name})", "",
             f"Matched sources: {len(cited)}. Removed identifiers: {len(audit['removed'])}.",
             f"[Audit log]({audit_path}). Source identity does not verify claim support. Review original passages."]
    if not cited:
        notes.append("No references matched the source registry. Do not use this as a sourced review.")
    for row in audit["rows"]:
        if row["label"] in cited:
            ref = ("https://doi.org/" + row["doi"] if row.get("doi")
                   else "https://pubmed.ncbi.nlm.nih.gov/" + row["pmid"] + "/")
            notes.append(f"- [{row['label']}]({ref}) {row['title']} ({row['tier']}; {row['verification']})")
    write_text(cycle / "ROBIN_LITE_FULL_REPORT.md", report.rstrip() + "\n\n" + "\n".join(notes) + "\n")
    checkpoint.mark(f"{cycle.name}.integrated_report")
    checkpoint.mark("integrated_report")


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
            write_text(path, "{}")

    def mark(self, stage: str) -> None:
        self.state[stage] = datetime.now(timezone.utc).isoformat()
        write_text(self.path, json.dumps(self.state, indent=2, sort_keys=True))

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
        "seed": settings.seed,
        "max_tokens": settings.max_tokens,
        **_provider_fields(settings),
        "version": __version__,
        "dry_run": settings.dry_run,
        "literature_email": config.literature_email,
        "literature_round1_limit": config.literature_round1_limit,
        "literature_round2_topk": config.literature_round2_topk,
        "falcon_subqueries": config.falcon_subqueries,
        "ranking_pair_count": config.ranking_pair_count,
        "round_2_enabled": config.round_2_enabled,
        "dependencies": _dependency_versions(),
    }
    if settings.connection is None:
        provenance["base_url"] = settings.base_url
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
                "# Model call metrics",
                "",
                f"- Model calls: {snapshot['calls']}",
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
    if isinstance(settings.connection, CodeBuddyConnection):
        provider = "WorkBuddy 本机 CLI"
        continuation = "请在网页通过 WorkBuddy 本机 CLI 接入相同模型，从「研究档案」打开本项目。继续研究请添加新数据；重试失败轮无需附件。"
    elif settings.connection is not None:
        provider = "兼容 API"
        continuation = "请在网页使用相同的 API 地址和模型，从「研究档案」打开本项目。继续研究请添加新数据；重试失败轮无需附件。"
    else:
        provider = "Qoder"
        command = (
            f"python -m deepseek_robin_lite.cli cycle --continue-from {shlex.quote(str(run_dir))} "
            f"--model {settings.model} --data D_new.csv" + (" --dry-run" if settings.dry_run else "")
        )
        continuation = f"""继续已完成的运行请提供新数据；恢复失败的轮次请去掉 `--data D_new.csv`。

```bash
{command}
```"""
    write_text(run_dir / "README.md", f"""# DeepSeek Robin-lite v{__version__}

RUN ID: `{read_run_id(run_dir)}` | {provider}: `{settings.model}` | 思考档位：{reasoning_effort(settings) or "未指定"} | Dry run: {settings.dry_run}
当前已完成 Cycle {last_cycle_index}。研究目标：{config.question_goal}

- [综合报告](ROBIN_LITE_FULL_REPORT.md) 和顶层快照对应最近一次成功运行。
- `cycle_N/` 保留各轮报告、文献依据、排名审计、输入摘要与状态（manifest.json、status.json）。
- `run_provenance.json` 记录首次运行环境；`run_metrics.json` 汇总模型调用。
- {continuation}
""")
