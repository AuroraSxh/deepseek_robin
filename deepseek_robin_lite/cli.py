"""Command-line entry point for DeepSeek Robin-lite (v2.1.0).

Two subcommands:

    # 1. 新建 run，跑 Cycle 1（D0 可选）
    python -m deepseek_robin_lite.cli run \
        --goal "Identify therapeutic candidates for dry AMD..." \
        --disease "dry age-related macular degeneration" \
        --data /abs/path/to/D0.csv \
        --email researcher@example.org

    # 2. 在已有 run_dir 起 Cycle N+1（必须有新湿实验数据）
    python -m deepseek_robin_lite.cli cycle \
        --continue-from /abs/path/to/robin_output/<label>_<timestamp> \
        --data /abs/path/to/D1.csv

Notes:
- ``--resume`` 让 run_robin_lite 复用磁盘 cache 的 prompt 结果（同 prompt 秒级返回）。
- Cycle 1 跑完会停在 ``cycle_1/experimental_recommendations.md``，等用户做湿实验。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.runner import run_next_cycle, run_robin_lite
from deepseek_robin_lite.utils import load_runs_index


def _collect_evidence_paths(evidence_dir: str | None, extra: list[str]) -> list[str]:
    paths: list[str] = []
    if evidence_dir:
        evidence_root = Path(evidence_dir).expanduser().resolve()
        if not evidence_root.exists():
            raise SystemExit(f"--evidence-dir does not exist: {evidence_root}")
        for path in evidence_root.rglob("*"):
            if path.is_file() and path.suffix.lower() in {".md", ".txt", ".pdf", ".csv", ".tsv", ".json"}:
                paths.append(str(path))
    paths.extend(str(Path(p).expanduser().resolve()) for p in extra if p.strip())
    return paths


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
    run_p.add_argument("--no-fulltext", action="store_true", help="跳过 Round 2 全文抓取")
    run_p.add_argument("--no-validate-dois", action="store_true")
    run_p.add_argument("--dry-run", action="store_true")
    run_p.add_argument("--model", default=os.getenv("DEEPSEEK_MODEL", "deepseek-v4-pro"))
    run_p.add_argument("--max-tokens", type=int, default=6500)
    run_p.add_argument("--max-concurrent", type=int, default=2)
    run_p.add_argument("--resume", action="store_true", help="复用磁盘 cache")

    # ---- cycle: 在已有 run_dir 起 Cycle N+1 ----
    cyc_p = sub.add_parser("cycle", help="在已有 run 起 Cycle N+1（必须有新湿实验数据）")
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
    cyc_p.add_argument("--data", action="append", default=[], required=True,
                       help="新湿实验数据 CSV/TSV/FCS (至少 1 个)")
    cyc_p.add_argument("--evidence-file", action="append", default=[], help="额外证据（继承 cycle 1 的为主）")
    cyc_p.add_argument("--dry-run", action="store_true")
    cyc_p.add_argument("--model", default=os.getenv("DEEPSEEK_MODEL", "deepseek-v4-pro"))
    cyc_p.add_argument("--max-tokens", type=int, default=6500)
    cyc_p.add_argument("--max-concurrent", type=int, default=2)

    # ---- list-runs: 列出所有 runs ----
    list_p = sub.add_parser("list-runs", help="列出 output_base_dir 下所有 runs（按时间倒序）")
    list_p.add_argument("--output-base-dir", default="robin_output")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        evidence_paths = _collect_evidence_paths(args.evidence_dir, args.evidence_file)
        data_paths = [str(Path(p).expanduser().resolve()) for p in args.data if p.strip()]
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
        )
        settings = DeepSeekSettings(
            model=args.model,
            max_tokens=args.max_tokens,
            max_concurrent_requests=args.max_concurrent,
            dry_run=args.dry_run,
        )
        run_dir = run_robin_lite(config, settings)
        print(f"OK: {run_dir.resolve()}")
        return 0

    if args.command == "cycle":
        data_paths = [str(Path(p).expanduser().resolve()) for p in args.data if p.strip()]
        if not data_paths:
            raise SystemExit("Cycle N+1 必须传至少一份新湿实验数据 (--data)")
        settings = DeepSeekSettings(
            model=args.model,
            max_tokens=args.max_tokens,
            max_concurrent_requests=args.max_concurrent,
            dry_run=args.dry_run,
        )
        run_dir = run_next_cycle(
            args.continue_from, data_paths, settings,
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
        print(f"\n继续某一个：\n  python -m deepseek_robin_lite.cli cycle --continue-from <run_id> --data D_new.csv")
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
