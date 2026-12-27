"""Command-line entry point for Robin-lite via local Qoder.

Examples:

    # 1. 新建 run，跑 Cycle 1（D0 可选）
    python -m deepseek_robin_lite.cli run \
        --goal "Identify therapeutic candidates for dry AMD..." \
        --disease "dry age-related macular degeneration" \
        --data /abs/path/to/D0.csv \
        --email researcher@example.org

    # 2. 恢复未完成的一轮；已完成时需用 --data 提供新数据
    python -m deepseek_robin_lite.cli cycle --continue-from <RUN_ID>
    python -m deepseek_robin_lite.cli cycle --continue-from <RUN_ID> --data D1.csv
    python -m deepseek_robin_lite.cli list-runs

Notes:
- 模拟运行及其续跑都需要显式传入 --dry-run。
- run 总是创建新目录；默认允许用 cycle 恢复原轮并复用 prompt 缓存。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.qoder import MODELS, normalize_model
from deepseek_robin_lite.runner import run_next_cycle, run_robin_lite
from deepseek_robin_lite.utils import load_runs_index


def format_run_error(exc: BaseException) -> str:
    """Do not send raw SDK tracebacks or credentials to the front end."""
    message = str(exc)
    message = re.sub(r"(?i)\b(?:sk-|bearer\s+)[\w.\-]+", "[redacted]", message)
    return f"{type(exc).__name__}: {' '.join(message.split())[:500]}"


def _collect_evidence_paths(evidence_dir: str | None, extra: list[str]) -> list[str]:
    paths: list[str] = []
    if evidence_dir:
        evidence_root = Path(evidence_dir).expanduser().resolve()
        if not evidence_root.is_dir():
            raise ValueError(f"--evidence-dir 不是目录: {evidence_root}")
        if ".runtime" in (part.casefold() for part in evidence_root.parts):
            raise ValueError("--evidence-dir 不能指向包含代理凭证的 .runtime 目录")
        for path in sorted(evidence_root.rglob("*")):
            # Do not ingest hidden prompt caches or follow links outside the evidence directory.
            if path.is_symlink() or any(p.startswith(".") for p in path.relative_to(evidence_root).parts):
                continue
            if path.name.casefold() in {"model-keys.json", "qoder_models_api_keys_for_codex.txt"}:
                continue
            if path.is_file() and path.suffix.lower() in {".md", ".txt", ".pdf", ".csv", ".tsv", ".json"}:
                paths.append(str(path))
    for extra_path in extra:
        path = Path(extra_path).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"--evidence-file 不是文件: {path}")
        paths.append(str(path))
    return list(dict.fromkeys(paths))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="deepseek_robin_lite", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    # ---- run: 新建 run + 跑 Cycle 1 ----
    run_p = sub.add_parser("run", help="新建 run 跑 Cycle 1（D0 可选，纯文献也能跑）")
    run_p.add_argument("--goal", required=True, help="研究目标")
    run_p.add_argument("--disease", default="", help="疾病/系统名")
    run_p.add_argument("--candidate-goal", default="", help="候选生成具体目标")
    run_p.add_argument("--evidence-dir", help="证据目录(md/txt/pdf/csv/tsv/json)")
    run_p.add_argument("--evidence-file", action="append", default=[], help="额外证据文件 (可重复)")
    run_p.add_argument("--data", action="append", default=[], help="Cycle 1 数据 CSV/TSV/FCS (可重复，可空)")
    run_p.add_argument("--email", default="", help="NCBI/Unpaywall politeness email")
    run_p.add_argument("--output-base-dir", default="robin_output")
    run_p.add_argument("--output-label", default="deepseek_robin_lite_cli")
    run_p.add_argument("--literature-queries", type=int, default=5)
    run_p.add_argument("--candidates", type=int, default=8)
    run_p.add_argument("--assays", type=int, default=5)
    run_p.add_argument("--ranking-pairs", type=int, default=20)
    run_p.add_argument("--falcon-subqueries", type=int, default=5)
    run_p.add_argument("--no-round-2", action="store_true", help="跳过 cycle 内 Round 2 闭环")
    run_p.add_argument("--no-fulltext", action="store_true", help="跳过文献全文获取")
    run_p.add_argument("--no-validate-dois", action="store_true")
    run_p.add_argument("--dry-run", action="store_true")
    run_p.add_argument("--max-tokens", type=int, default=6500)
    run_p.add_argument("--max-concurrent", type=int, choices=range(1, 5), default=2)
    run_p.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True,
                       help="允许恢复未完成的轮次并复用 prompt 缓存（默认开启）")

    # ---- cycle: 在已有 run_dir 起 Cycle N+1 ----
    cyc_p = sub.add_parser("cycle", help="恢复未完成的 Cycle，或提供新数据开始下一轮")
    cyc_p.add_argument(
        "--continue-from",
        required=True,
        help="run_id (例 dryamd-K9Q2X8) 或 run_dir 完整路径"
    )
    cyc_p.add_argument(
        "--output-base-dir",
        default="robin_output",
        help="搜索 run_id 时的根目录（默认 robin_output）",
    )
    cyc_p.add_argument("--data", action="append", default=[],
                       help="开启下一轮必须提供新数据 CSV/TSV/FCS；恢复原轮时请勿传入")
    cyc_p.add_argument("--evidence-file", action="append", default=[], help="额外证据（继承 cycle 1 的为主）")
    cyc_p.add_argument("--dry-run", action="store_true")
    cyc_p.add_argument("--max-tokens", type=int, help="覆盖旧的 token 上限")
    cyc_p.add_argument("--max-concurrent", type=int, choices=range(1, 5), help="覆盖旧的并发上限")
    for command in (run_p, cyc_p):
        command.add_argument(
            "--model", choices=[*MODELS, *MODELS.values()],
            default="deepseek" if command is run_p else None,
            help="本机 Qoder 模型别名或 ID（新建默认 deepseek，续跑默认沿用上轮模型）",
        )

    # ---- list-runs: 列出所有 runs ----
    list_p = sub.add_parser("list-runs", help="列出 output_base_dir 下所有 runs（按时间倒序）")
    list_p.add_argument("--output-base-dir", default="robin_output")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _execute(args)
    except Exception as exc:
        print(format_run_error(exc), file=sys.stderr)
        return 1


def _execute(args: argparse.Namespace) -> int:
    if args.command in ("run", "cycle"):
        settings_overrides = {"dry_run": args.dry_run}
        if args.model is not None:
            settings_overrides["model"] = normalize_model(args.model)
        if args.max_tokens is not None:
            settings_overrides["max_tokens"] = args.max_tokens
        if args.max_concurrent is not None:
            settings_overrides["max_concurrent_requests"] = args.max_concurrent
        data_paths = [str(Path(p).expanduser().resolve()) for p in args.data if p.strip()]
        evidence_paths = _collect_evidence_paths(getattr(args, "evidence_dir", None), args.evidence_file)

    if args.command == "run":
        config = RobinLiteConfiguration(
            question_goal=args.goal,
            disease_name=args.disease,
            candidate_generation_goal=args.candidate_goal,
            evidence_file_paths=evidence_paths,
            data_file_paths=data_paths,
            output_label=args.output_label,
            output_base_dir=args.output_base_dir,
            literature_query_count=args.literature_queries,
            candidate_count=args.candidates,
            assay_count=args.assays,
            ranking_pair_count=args.ranking_pairs,
            falcon_subqueries=args.falcon_subqueries,
            round_2_enabled=not args.no_round_2,
            use_fulltext_round2=not args.no_fulltext,
            validate_dois=not args.no_validate_dois,
            literature_email=args.email,
            resume_existing=args.resume,
            use_prompt_cache=args.resume,
        )
        settings = DeepSeekSettings(cache_enabled=args.resume, **settings_overrides)
        run_dir = run_robin_lite(config, settings)
        print(f"OK: {run_dir.resolve()}")
        return 0

    if args.command == "cycle":
        run_dir = run_next_cycle(
            args.continue_from, data_paths,
            config_overrides={"evidence_file_paths": evidence_paths} if evidence_paths else {},
            settings_overrides=settings_overrides,
            output_base_dir=args.output_base_dir,
        )
        print(f"OK: {run_dir}")
        return 0

    if args.command == "list-runs":
        base = Path(args.output_base_dir).expanduser()
        index = load_runs_index(base)
        if not index:
            print(f"📂 {base} 下没有任何 run（或没有 runs_index.json）")
            return 0
        rows = sorted(
            index.items(),
            key=lambda kv: kv[1].get("last_updated", ""),
            reverse=True,
        )
        print(f"📂 {base} 下的 runs（{len(rows)} 个，按更新时间倒序）:\n")
        # 计算最长 run_id 用于对齐
        max_id = max(len(rid) for rid, _ in rows)
        for run_id, meta in rows:
            disease = meta.get("disease_name", "") or "(未指定 disease)"
            last_cycle = meta.get("last_cycle", "?")
            updated = meta.get("last_updated", "")[:16].replace("T", " ")
            run_dir = meta.get("run_dir", "")
            print(f"  {run_id.ljust(max_id)}  Cycle {last_cycle}  {updated}  {disease[:50]}")
            print(f"  {' ' * max_id}    {run_dir}")
        print("\n恢复原轮：python -m deepseek_robin_lite.cli cycle --continue-from <run_id> --model <原模型>")
        print("开启下一轮加 --data D_new.csv；模拟运行请始终加 --dry-run。")
        return 0

    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
