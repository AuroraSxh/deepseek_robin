"""Local tabular data summaries for DeepSeek Robin-lite (Finch-like, P1-5).

This module produces:
- A markdown summary per input file (kept for backwards compatibility).
- A unified ``data_analysis/consensus_results.csv`` with one row per
  (file, entity, effect) so downstream agents can reason over results uniformly.
- Real statistics for the three table flavours Robin's Finch covers:
  RNA-seq differential expression, flow cytometry (MFI / %positive +
  Mann-Whitney + Benjamini-Hochberg), and screening assays (z-score hit list).
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable

import pandas as pd

from deepseek_robin_lite.configuration import RobinLiteConfiguration
from deepseek_robin_lite.utils import write_text


CONSENSUS_COLUMNS = [
    "table_path",
    "table_kind",
    "entity",
    "effect_name",
    "effect_value",
    "p_value",
    "p_adjusted",
    "direction",
    "hit",
    "notes",
]


@dataclass
class ConsensusRow:
    table_path: str
    table_kind: str
    entity: str
    effect_name: str = ""
    effect_value: float | str = ""
    p_value: float | str = ""
    p_adjusted: float | str = ""
    direction: str = ""
    hit: bool = False
    notes: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "table_path": self.table_path,
            "table_kind": self.table_kind,
            "entity": self.entity,
            "effect_name": self.effect_name,
            "effect_value": _fmt_number(self.effect_value),
            "p_value": _fmt_number(self.p_value),
            "p_adjusted": _fmt_number(self.p_adjusted),
            "direction": self.direction,
            "hit": "1" if self.hit else "0",
            "notes": self.notes,
        }


@dataclass
class TableAnalysis:
    table_path: str
    table_kind: str
    rows: list[ConsensusRow] = field(default_factory=list)
    markdown_sections: list[str] = field(default_factory=list)


def _fmt_number(value: float | str) -> str:
    if value == "" or value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, float) and math.isnan(value):
        return ""
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def analyze_data_files(config: RobinLiteConfiguration, run_dir: Path) -> str:
    if not config.data_file_paths:
        return ""

    data_dir = run_dir / "data_analysis"
    data_dir.mkdir(exist_ok=True)
    summaries: list[str] = []
    all_consensus_rows: list[ConsensusRow] = []
    all_analyses: list[TableAnalysis] = []

    for raw_path in config.data_file_paths:
        if not raw_path or not raw_path.strip():
            continue
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            raise ValueError(f"Data file path must be absolute: {raw_path}")
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Data file does not exist: {path}")

        analysis = analyze_table(path)
        summary = render_markdown(analysis)
        write_text(data_dir / f"{path.stem}_summary.md", summary)
        summaries.append(summary)
        all_consensus_rows.extend(analysis.rows)
        all_analyses.append(analysis)

    context = "\n\n".join(summaries)
    write_text(data_dir / "data_analysis_context.md", context)
    consensus_path = data_dir / "consensus_results.csv"
    _write_consensus_csv(consensus_path, all_consensus_rows)
    # Robin-aligned hash-keyed mirror + flow_results decomposition + results JSON.
    _write_robin_aligned_layout(data_dir, all_analyses, all_consensus_rows)
    config.data_analysis_context = context
    return context


def _write_robin_aligned_layout(
    data_dir: Path,
    analyses: list[TableAnalysis],
    consensus_rows: list[ConsensusRow],
) -> None:
    """Mirror Robin's ``data_analysis/<hash>/`` structure for tool compatibility.

    Robin's reference output places the consensus CSV under an 8-char hash
    directory and, for flow-cytometry inputs, splits per-condition replicates
    into ``flow_results/flow_results_N.csv``. A top-level
    ``results_<timestamp>.json`` records the full structured analysis.
    """

    if not analyses:
        return
    digest_input = "|".join(sorted(a.table_path for a in analyses))
    hash_dir = data_dir / hashlib.sha256(digest_input.encode("utf-8")).hexdigest()[:8]
    hash_dir.mkdir(exist_ok=True)

    # Mirror consensus_results.csv into the hash dir.
    _write_consensus_csv(hash_dir / "consensus_results.csv", consensus_rows)

    # Flow-results split: one CSV per group/condition row of any flow table.
    flow_analyses = [a for a in analyses if "flow" in a.table_kind.lower()]
    if flow_analyses:
        flow_dir = hash_dir / "flow_results"
        flow_dir.mkdir(exist_ok=True)
        for flow_analysis in flow_analyses:
            try:
                df = pd.read_csv(
                    flow_analysis.table_path,
                    sep="\t" if flow_analysis.table_path.lower().endswith((".tsv", ".tab")) else ",",
                )
            except Exception:  # noqa: BLE001
                continue
            entity_col = _detect_key_columns(df).get("entity_column") or df.columns[0]
            for index, (_, row) in enumerate(df.iterrows()):
                row_path = flow_dir / f"flow_results_{index}.csv"
                df.iloc[[index]].to_csv(row_path, index=False)

    # Structured results sidecar with timestamp (Robin convention).
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    sidecar = {
        "timestamp": timestamp,
        "analyses": [
            {
                "table_path": a.table_path,
                "table_kind": a.table_kind,
                "consensus_rows": [r.to_dict() for r in a.rows],
            }
            for a in analyses
        ],
    }
    (data_dir / f"results_{timestamp}.json").write_text(
        json.dumps(sidecar, indent=2, sort_keys=True), encoding="utf-8"
    )


def _write_consensus_csv(path: Path, rows: Iterable[ConsensusRow]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CONSENSUS_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row.to_dict())


def analyze_table(path: Path) -> TableAnalysis:
    suffix = path.suffix.lower()
    if suffix == ".fcs":
        return _analyze_fcs(path)
    sep = "\t" if suffix in {".tsv", ".tab"} else ","
    df = pd.read_csv(path, sep=sep)
    kind = _detect_table_kind(df)
    analysis = TableAnalysis(table_path=str(path), table_kind=kind)
    analysis.markdown_sections.extend(_shape_and_columns(df, path))
    analysis.markdown_sections.append(f"- Detected table type: {kind}")

    if "RNA-seq" in kind:
        rows, md = _rna_seq_analysis(df, str(path), kind)
    elif "flow cytometry" in kind:
        rows, md = _flow_summary_analysis(df, str(path), kind)
    elif "screen" in kind or "perturbation" in kind:
        rows, md = _screen_analysis(df, str(path), kind)
    else:
        rows, md = _generic_analysis(df, str(path), kind)

    analysis.rows.extend(rows)
    analysis.markdown_sections.extend(md)

    numeric_cols = list(df.select_dtypes(include="number").columns)
    if numeric_cols:
        desc = df[numeric_cols].describe().transpose()
        analysis.markdown_sections.extend(["", "## Numeric Column Summary", "", _frame_to_markdown(desc.reset_index())])

    analysis.markdown_sections.extend(["", "## First Rows", "", _frame_to_markdown(df.head(10))])
    return analysis


def render_markdown(analysis: TableAnalysis) -> str:
    head = [
        f"# Data Summary: {Path(analysis.table_path).name}",
        "",
        f"- Path: {analysis.table_path}",
    ]
    return "\n".join(head + analysis.markdown_sections + [""])


# ---------------------------------------------------------------------------
# Table kind detection
# ---------------------------------------------------------------------------


def _detect_table_kind(df: pd.DataFrame) -> str:
    columns = {str(col).lower() for col in df.columns}
    joined = " ".join(columns)
    if any(token in joined for token in ["log2fc", "logfc", "padj", "fdr", "gene_symbol", "gene symbol"]):
        return "RNA-seq / differential expression result table"
    if any(token in joined for token in ["mfi", "mean_intensity", "median_intensity", "fluorescence", "flow", "cd4", "cd8", "%positive", "percent_positive"]):
        return "flow cytometry summary table"
    if any(token in joined for token in ["drug", "compound", "treatment", "perturbation", "screen", "z_score", "zscore"]):
        return "perturbation or screening result table"
    return "generic experimental result table"


def _detect_key_columns(df: pd.DataFrame) -> dict[str, str | None]:
    lower_map = {str(col).lower(): str(col) for col in df.columns}

    def find_any(candidates: list[str]) -> str | None:
        for candidate in candidates:
            for lower, original in lower_map.items():
                if candidate in lower:
                    return original
        return None

    return {
        "entity_column": find_any(
            ["gene", "symbol", "protein", "target", "treatment", "drug", "compound", "condition", "name", "id"]
        ),
        "pvalue_column": find_any(["padj", "adj_p", "adj.p", "fdr", "qval", "p_value", "p_val", "pvalue", "p.val"]),
        "effect_column": find_any(
            ["log2fc", "logfc", "fold", "effect", "estimate", "score", "mean_intensity", "median_intensity", "mfi"]
        ),
        "group_column": find_any(["group", "condition", "treatment", "cohort", "arm"]),
        "value_column": find_any(["intensity", "value", "expression", "abundance", "mfi", "score"]),
    }


# ---------------------------------------------------------------------------
# RNA-seq
# ---------------------------------------------------------------------------


def _rna_seq_analysis(df: pd.DataFrame, path: str, kind: str) -> tuple[list[ConsensusRow], list[str]]:
    keys = _detect_key_columns(df)
    p_col = keys.get("pvalue_column")
    effect_col = keys.get("effect_column")
    entity_col = keys.get("entity_column")
    md = ["", "## Finch-like RNA-seq Interpretation", ""]
    rows: list[ConsensusRow] = []
    if not p_col or not effect_col:
        md.append("- Could not detect padj/log2fc columns; falling back to generic interpretation.")
        return rows, md

    work = df.copy()
    work[p_col] = pd.to_numeric(work[p_col], errors="coerce")
    work[effect_col] = pd.to_numeric(work[effect_col], errors="coerce")

    significant = work[(work[p_col] <= 0.05) & work[effect_col].notna()]
    up = significant[significant[effect_col] > 0]
    down = significant[significant[effect_col] < 0]
    strata = {
        "padj<=0.001": work[work[p_col] <= 0.001],
        "padj<=0.01": work[work[p_col] <= 0.01],
        "padj<=0.05": work[work[p_col] <= 0.05],
    }
    md.append(f"- Total rows: {len(work)}")
    md.append(f"- Significant rows at {p_col} <= 0.05: {len(significant)} ({len(up)} up, {len(down)} down)")
    for label, frame in strata.items():
        md.append(f"- {label}: {len(frame)} genes")

    if entity_col:
        top_up = up.sort_values(effect_col, ascending=False).head(10)
        top_down = down.sort_values(effect_col, ascending=True).head(10)
        if not top_up.empty:
            md.append("- Top up-regulated: " + ", ".join(str(x) for x in top_up[entity_col].head(10)))
        if not top_down.empty:
            md.append("- Top down-regulated: " + ", ".join(str(x) for x in top_down[entity_col].head(10)))

        for _, row in pd.concat([top_up, top_down]).iterrows():
            effect_value = row[effect_col]
            p_value = row[p_col]
            rows.append(
                ConsensusRow(
                    table_path=path,
                    table_kind=kind,
                    entity=str(row[entity_col]),
                    effect_name=str(effect_col),
                    effect_value=float(effect_value) if pd.notna(effect_value) else "",
                    p_adjusted=float(p_value) if pd.notna(p_value) else "",
                    direction="up" if effect_value > 0 else "down",
                    hit=bool(pd.notna(p_value) and p_value <= 0.05),
                    notes="top DE gene",
                )
            )
    return rows, md


# ---------------------------------------------------------------------------
# Flow cytometry summary tables
# ---------------------------------------------------------------------------


def _flow_summary_analysis(df: pd.DataFrame, path: str, kind: str) -> tuple[list[ConsensusRow], list[str]]:
    keys = _detect_key_columns(df)
    md = ["", "## Finch-like Flow Cytometry Interpretation", ""]
    entity_col = keys.get("entity_column") or "condition"
    effect_col = keys.get("effect_column")
    group_col = keys.get("group_column")
    value_col = keys.get("value_column") or effect_col
    rows: list[ConsensusRow] = []

    if effect_col and effect_col in df:
        work = df.copy()
        work[effect_col] = pd.to_numeric(work[effect_col], errors="coerce")
        ranked = work.sort_values(effect_col, ascending=False, na_position="last")
        if entity_col in ranked:
            md.append("- Highest-signal rows:")
            md.append(_frame_to_markdown(ranked.head(10)))

    if group_col and value_col and group_col in df and value_col in df:
        groups = df[group_col].dropna().unique().tolist()
        if len(groups) >= 2:
            from itertools import combinations

            try:
                from scipy.stats import mannwhitneyu  # type: ignore[import-not-found]
            except ImportError:
                md.append("- scipy missing; skipped Mann-Whitney U comparisons.")
                return rows, md

            results = []
            for g1, g2 in combinations(groups, 2):
                values_1 = pd.to_numeric(df.loc[df[group_col] == g1, value_col], errors="coerce").dropna()
                values_2 = pd.to_numeric(df.loc[df[group_col] == g2, value_col], errors="coerce").dropna()
                if len(values_1) < 2 or len(values_2) < 2:
                    continue
                try:
                    stat = mannwhitneyu(values_1, values_2, alternative="two-sided")
                except ValueError:
                    continue
                results.append((g1, g2, float(stat.statistic), float(stat.pvalue)))
            if results:
                p_values = [p for *_, p in results]
                adj_p_values = _benjamini_hochberg(p_values)
                md.append("")
                md.append("- Mann-Whitney U on " + value_col + " across groups (BH-adjusted):")
                for (g1, g2, statistic, pval), adj in zip(results, adj_p_values):
                    md.append(f"    - {g1} vs {g2}: U={statistic:.3f}, p={pval:.3g}, padj={adj:.3g}")
                    rows.append(
                        ConsensusRow(
                            table_path=path,
                            table_kind=kind,
                            entity=f"{g1}_vs_{g2}",
                            effect_name=f"MannWhitneyU({value_col})",
                            effect_value=statistic,
                            p_value=pval,
                            p_adjusted=adj,
                            direction="",
                            hit=adj <= 0.05,
                            notes="flow group comparison",
                        )
                    )
    return rows, md


# ---------------------------------------------------------------------------
# Screen z-score
# ---------------------------------------------------------------------------


def _screen_analysis(df: pd.DataFrame, path: str, kind: str) -> tuple[list[ConsensusRow], list[str]]:
    keys = _detect_key_columns(df)
    entity_col = keys.get("entity_column")
    effect_col = keys.get("effect_column") or keys.get("value_column")
    md = ["", "## Finch-like Screen Interpretation", ""]
    rows: list[ConsensusRow] = []
    if not effect_col or effect_col not in df:
        md.append("- No effect/score column detected; skipping z-score hit list.")
        return rows, md

    work = df.copy()
    work[effect_col] = pd.to_numeric(work[effect_col], errors="coerce")
    mean = work[effect_col].mean()
    std = work[effect_col].std(ddof=0)
    if not std or pd.isna(std) or std == 0:
        md.append("- Zero variance on effect column; cannot compute z-scores.")
        return rows, md

    work["_z"] = (work[effect_col] - mean) / std
    threshold = 2.0
    hits = work[work["_z"].abs() >= threshold]
    md.append(
        f"- mean={mean:.3g} std={std:.3g}; flagged {len(hits)} rows with |z|>={threshold:.1f} as hits."
    )
    if entity_col and not hits.empty:
        display = hits.sort_values("_z", key=lambda s: s.abs(), ascending=False)[
            [entity_col, effect_col, "_z"]
        ].head(20)
        md.append(_frame_to_markdown(display))
        for _, row in display.iterrows():
            rows.append(
                ConsensusRow(
                    table_path=path,
                    table_kind=kind,
                    entity=str(row[entity_col]),
                    effect_name=str(effect_col),
                    effect_value=float(row[effect_col]) if pd.notna(row[effect_col]) else "",
                    p_value="",
                    p_adjusted="",
                    direction="up" if row["_z"] > 0 else "down",
                    hit=True,
                    notes=f"|z|={abs(row['_z']):.2f}",
                )
            )
    return rows, md


# ---------------------------------------------------------------------------
# Generic table
# ---------------------------------------------------------------------------


def _generic_analysis(df: pd.DataFrame, path: str, kind: str) -> tuple[list[ConsensusRow], list[str]]:
    md = ["", "## Finch-like Generic Interpretation", ""]
    rows: list[ConsensusRow] = []
    if df.empty:
        md.append("- Empty table; nothing to interpret.")
        return rows, md
    numeric_cols = list(df.select_dtypes(include="number").columns)
    if not numeric_cols:
        md.append("- No numeric columns; treating table as evidence text only.")
        return rows, md
    sort_col = numeric_cols[0]
    sorted_df = df.sort_values(sort_col, ascending=False).head(10)
    md.append(f"- Top rows by {sort_col}:")
    md.append(_frame_to_markdown(sorted_df))
    return rows, md


# ---------------------------------------------------------------------------
# FCS reading
# ---------------------------------------------------------------------------


def _analyze_fcs(path: Path) -> TableAnalysis:
    analysis = TableAnalysis(table_path=str(path), table_kind="raw flow cytometry (FCS)")
    df = _read_fcs(path)
    if df is None or df.empty:
        analysis.markdown_sections.append(
            "- Unable to read FCS file (need ``flowio`` or ``fcsparser``)."
        )
        return analysis
    analysis.markdown_sections.append(f"- Shape: {df.shape[0]} events x {df.shape[1]} channels")
    analysis.markdown_sections.append("- Channels: " + ", ".join(map(str, df.columns)))
    summary = df.describe().transpose().reset_index().rename(columns={"index": "channel"})
    analysis.markdown_sections.append("")
    analysis.markdown_sections.append("## Channel summary")
    analysis.markdown_sections.append("")
    analysis.markdown_sections.append(_frame_to_markdown(summary))
    for channel in df.columns:
        median = df[channel].median()
        positive_frac = float((df[channel] > median * 1.5).mean()) if median > 0 else 0.0
        analysis.rows.append(
            ConsensusRow(
                table_path=str(path),
                table_kind="raw flow cytometry (FCS)",
                entity=str(channel),
                effect_name="median_intensity",
                effect_value=float(median),
                notes=f"%>1.5*median={positive_frac:.3f}",
                hit=positive_frac > 0.1,
            )
        )
    return analysis


def _read_fcs(path: Path) -> pd.DataFrame | None:
    try:
        import fcsparser  # type: ignore[import-not-found]

        _, data = fcsparser.parse(str(path), reformat_meta=True)
        return data
    except Exception:  # noqa: BLE001
        pass
    try:
        import flowio  # type: ignore[import-not-found]

        fcs = flowio.FlowData(str(path))
        channels = [
            fcs.channels[str(i)]["PnN"] if str(i) in fcs.channels else f"ch{i}"
            for i in range(1, fcs.channel_count + 1)
        ]
        events = pd.DataFrame(fcs.events, columns=channels)
        return events
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _shape_and_columns(df: pd.DataFrame, path: Path) -> list[str]:
    return [
        "",
        f"- Shape: {df.shape[0]} rows x {df.shape[1]} columns",
        f"- Columns: {', '.join(str(col) for col in df.columns)}",
        "",
        "## Finch-like Local Interpretation",
        "",
    ]


def _benjamini_hochberg(pvals: list[float]) -> list[float]:
    n = len(pvals)
    if n == 0:
        return []
    ranked = sorted(((p, i) for i, p in enumerate(pvals)), key=lambda x: x[0])
    adj = [0.0] * n
    prev = 1.0
    for rank, (p, original_index) in enumerate(ranked, start=1):
        value = min(prev, p * n / rank)
        adj[original_index] = value
        prev = value
    # Enforce monotonicity going back through ranked order.
    last = 1.0
    for _, original_index in reversed(ranked):
        last = min(last, adj[original_index])
        adj[original_index] = last
    return adj


def _frame_to_markdown(df: pd.DataFrame) -> str:
    if df.empty:
        return "[empty]"
    display = df.copy()
    display.columns = [str(col) for col in display.columns]
    rows = ["| " + " | ".join(display.columns) + " |", "| " + " | ".join("---" for _ in display.columns) + " |"]
    for _, row in display.iterrows():
        values = []
        for col in display.columns:
            value = row[col]
            text = "" if pd.isna(value) else str(value)
            values.append(text.replace("|", "\\|").replace("\n", " ")[:500])
        rows.append("| " + " | ".join(values) + " |")
    return "\n".join(rows)


# Kept for backwards compatibility — older code imports ``summarize_table``.
def summarize_table(path: Path) -> str:
    analysis = analyze_table(path)
    return render_markdown(analysis)
