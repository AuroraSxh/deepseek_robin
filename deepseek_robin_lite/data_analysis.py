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
import re
from dataclasses import dataclass, field
from datetime import datetime
from itertools import combinations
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
    sha256: str = ""


def _fmt_number(value: float | str) -> str:
    if value == "" or value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return ""
    if isinstance(value, float):
        return repr(value)
    return str(value)


def analyze_data_files(config: RobinLiteConfiguration, run_dir: Path) -> str:
    if not config.data_file_paths:
        return ""

    data_dir = run_dir / "data_analysis"
    data_dir.mkdir(exist_ok=True)
    summaries: list[str] = []
    all_consensus_rows: list[ConsensusRow] = []
    all_analyses: list[TableAnalysis] = []
    used_stems: set[str] = set()

    for raw_path in config.data_file_paths:
        if not raw_path or not str(raw_path).strip():
            continue
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            raise ValueError(f"Data file path must be absolute: {raw_path}")
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Data file does not exist: {path}")

        analysis = analyze_table(path)
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        analysis.sha256 = digest.hexdigest()
        summary = render_markdown(analysis)
        stem = path.stem
        index = 1
        while stem.casefold() in used_stems:
            index += 1
            stem = f"{path.stem}_{index}"
        used_stems.add(stem.casefold())
        write_text(data_dir / f"{stem}_summary.md", summary)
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
    digest_input = json.dumps([(a.table_path, a.sha256) for a in analyses])
    hash_dir = data_dir / hashlib.sha256(digest_input.encode("utf-8")).hexdigest()[:8]
    hash_dir.mkdir(exist_ok=True)

    # Mirror consensus_results.csv into the hash dir.
    _write_consensus_csv(hash_dir / "consensus_results.csv", consensus_rows)

    # Flow-results split: one CSV per group/condition row of any flow table.
    flow_analyses = [a for a in analyses if a.table_kind == "flow cytometry summary table"]
    if flow_analyses:
        flow_dir = hash_dir / "flow_results"
        flow_dir.mkdir(exist_ok=True)
        output_index = 0
        for flow_analysis in flow_analyses:
            df = _read_table(Path(flow_analysis.table_path))
            for index in range(len(df)):
                row_path = flow_dir / f"flow_results_{output_index}.csv"
                df.iloc[[index]].to_csv(row_path, index=False)
                output_index += 1

    # Structured results sidecar with timestamp (Robin convention).
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    sidecar = {
        "timestamp": timestamp,
        "analyses": [
            {
                "table_path": a.table_path,
                "sha256": a.sha256,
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


def _read_table(path: Path) -> pd.DataFrame:
    sep = "\t" if path.suffix.lower() in {".tsv", ".tab"} else ","
    # pandas otherwise renames duplicate headers and can infer an unintended index.
    with path.open(encoding="utf-8-sig", newline="") as stream:
        header = next((row for row in csv.reader(stream, delimiter=sep) if row), [])
    if not header or len(set(name.strip().casefold() for name in header)) != len(header):
        raise ValueError(f"Missing or duplicate column headers: {path}")
    if len(header) == 1 and ("\t" in header[0] or "," in header[0] or ";" in header[0]):
        raise ValueError(f"Unexpected column separator for {path.suffix} file: {path}")
    identifiers = _ENTITIES + _GROUPS + _SAMPLES
    dtypes = {col: "string" for col in header if _label(col) in identifiers}
    df = pd.read_csv(path, sep=sep, dtype=dtypes)
    if not isinstance(df.index, pd.RangeIndex):
        raise ValueError(f"Data width exceeds number of column headers: {path}")
    df = df.dropna(how="all")
    if df.empty:
        raise ValueError(f"No data rows in {path}")
    return df


def analyze_table(path: Path) -> TableAnalysis:
    if path.suffix.lower() == ".fcs":
        return _analyze_fcs(path)
    df = _read_table(path)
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
        desc = df[numeric_cols].replace([math.inf, -math.inf], math.nan).describe().transpose()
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


def _label(column: str) -> str:
    return re.sub(r"[\s_.-]+", "", str(column).casefold())


# Match complete labels: "subgroup_code" and "p_value" must not become
# "group" and "value", respectively.
_ENTITIES = (
    "genesymbol", "gene", "symbol", "geneid", "protein", "target", "compound",
    "drug", "treatment", "condition", "group", "name", "id",
)
_GROUPS = ("group", "groupid", "condition", "treatment", "cohort", "arm")
_SAMPLES = ("sample", "sampleid", "subject", "subjectid", "participantid", "donor", "donorid")
_RAW_P = ("pvalue", "pval", "p")
_ADJUSTED_P = (
    "padj", "adjp", "adjpval", "adjpvalue", "adjustedpvalue", "pvaladj", "pvalueadj",
    "fdr", "qval", "qvalue",
)
_LOG_EFFECTS = ("log2fc", "logfc", "log2foldchange", "logfoldchange", "avglog2fc", "avglogfc")
_SIGNED_EFFECTS = _LOG_EFFECTS + ("effect", "estimate")
_SIGNALS = ("meanintensity", "medianintensity", "mfi", "fluorescence", "%positive", "percentpositive")
_SCORES = ("zscore", "score")
_VALUES = ("intensity", "value", "expression", "abundance")
_SUMMARY_ERRORS = ("stderr", "stderror", "sem", "standarderror", "stddev", "sd", "std")


def _matching(df: pd.DataFrame, labels: tuple[str, ...]) -> list[str]:
    return [col for col in df.columns if _label(col) in labels]


def _detect_table_kind(df: pd.DataFrame) -> str:
    columns = {_label(col) for col in df.columns}
    if columns.intersection(_SIGNALS + ("flow", "flowcytometry")):
        return "flow cytometry summary table"
    if columns.intersection(_LOG_EFFECTS + ("gene", "genesymbol", "geneid")):
        return "RNA-seq / differential expression result table"
    if columns.intersection(("drug", "compound", "treatment", "perturbation", "screen", "zscore")):
        return "perturbation or screening result table"
    return "generic experimental result table"


def _detect_key_columns(df: pd.DataFrame) -> dict[str, str | None]:
    lower_map = {_label(col): col for col in df.columns}

    def find_any(candidates: tuple[str, ...]) -> str | None:
        return next((lower_map[c] for c in candidates if c in lower_map), None)

    return {
        "entity_column": find_any(_ENTITIES),
        "pvalue_column": find_any(_ADJUSTED_P + _RAW_P),
        "effect_column": find_any(_SIGNED_EFFECTS + _SCORES + _SIGNALS),
        "group_column": find_any(_GROUPS),
        "value_column": find_any(_SIGNALS + _VALUES + _SCORES),
    }


def _finite(values: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(values):
        return pd.Series(math.nan, index=values.index)
    return pd.to_numeric(values, errors="coerce").replace([math.inf, -math.inf], math.nan)


def _test_results(df: pd.DataFrame, md: list[str]) -> tuple[pd.Series, pd.Series] | None:
    raw_cols = _matching(df, _RAW_P)
    adjusted_cols = _matching(df, _ADJUSTED_P)
    if len(raw_cols) > 1 or len(adjusted_cols) > 1:
        md.append("- Ambiguous p-value columns; significance testing skipped.")
        return None

    def probabilities(col: str) -> pd.Series:
        values = _finite(df[col])
        return values.where(values.between(0, 1))

    raw = pd.Series(math.nan, index=df.index)
    if raw_cols:
        raw = probabilities(raw_cols[0])
    if adjusted_cols:
        # Never fill missing supplied adjustments with uncorrected p-values.
        adj = probabilities(adjusted_cols[0])
        md.append(f"- Using supplied adjusted values from {adjusted_cols[0]}.")
    elif raw_cols:
        # Keep the whole family, even when some effect sizes/labels are missing.
        valid = raw.dropna()
        adj = pd.Series(math.nan, index=df.index)
        adj.loc[valid.index] = _benjamini_hochberg(valid.tolist())
        md.append(
            f"- BH correction across all {len(valid)} valid {raw_cols[0]} values in this file. "
            "Filtered input may not represent the full family of tests."
        )
    else:
        md.append("- No p-value column; significance testing skipped.")
        return None
    return raw, adj


# ---------------------------------------------------------------------------
# RNA-seq
# ---------------------------------------------------------------------------


def _rna_seq_analysis(df: pd.DataFrame, path: str, kind: str) -> tuple[list[ConsensusRow], list[str]]:
    md = ["", "## Finch-like RNA-seq Interpretation", ""]
    cols = _matching(df, _SIGNED_EFFECTS)
    entity_col = _detect_key_columns(df)["entity_column"]
    if len(cols) != 1 or not entity_col:
        md.append("- Need one signed effect and an entity column; interpretation skipped.")
        return [], md
    return _summarize_tests(df, path, kind, md, entity_col, cols[0], signed=True)


def _summarize_tests(
    df: pd.DataFrame,
    path: str,
    kind: str,
    md: list[str],
    entity_col: str,
    effect_col: str,
    *,
    signed: bool,
) -> tuple[list[ConsensusRow], list[str]]:
    tests = _test_results(df, md)
    if tests is None:
        return [], md
    raw, adj = tests
    effects = _finite(df[effect_col])
    entities = df[entity_col].astype("string").str.strip().replace("", pd.NA)
    valid = effects.notna() & adj.notna() & entities.notna()
    significant = valid & (adj <= 0.05)
    md.append(
        f"- Total rows: {len(df)}; excluded {int((~valid).sum())} for missing entity, "
        "non-finite effect or missing/invalid adjusted p."
    )
    md.append(f"- Significant rows at adjusted p <= 0.05: {int(significant.sum())}")
    if signed:
        for limit in (0.001, 0.01, 0.05):
            md.append(f"- padj<={limit}: {int((valid & (adj <= limit)).sum())} rows")
        up = effects[significant & (effects > 0)].nlargest(10)
        down = effects[significant & (effects < 0)].nsmallest(10)
        for label, group in (("up", up), ("down", down)):
            if not group.empty:
                md.append(f"- Top {label}-regulated: " + ", ".join(entities.loc[group.index]))
        selected = [*up.index, *down.index]
        md.append("- Consensus includes up to 10 significant rows per direction.")
    else:
        selected = adj[valid].sort_values(kind="stable").index
        md.append("- Input summary statistics; no new group test or direction inferred.")
        if significant.any():
            md.append("- Lowest adjusted p (significant): " + ", ".join(
                entities.loc[adj[significant].nsmallest(10).index]
            ))
    adjustment = "supplied adjusted p" if _matching(df, _ADJUSTED_P) else "BH within input file"
    rows = []
    for i in selected:
        direction = ("up" if effects[i] > 0 else "down") if signed else ""
        rows.append(ConsensusRow(
            table_path=path,
            table_kind=kind,
            entity=entities[i],
            effect_name=effect_col,
            effect_value=float(effects[i]),
            p_value=float(raw[i]) if pd.notna(raw[i]) else "",
            p_adjusted=float(adj[i]),
            direction=direction,
            hit=bool(significant[i]),
            notes=adjustment,
        ))
    return rows, md


# ---------------------------------------------------------------------------
# Flow cytometry summary tables
# ---------------------------------------------------------------------------


def _flow_summary_analysis(df: pd.DataFrame, path: str, kind: str) -> tuple[list[ConsensusRow], list[str]]:
    md = ["", "## Finch-like Flow Cytometry Interpretation", ""]
    group_cols = _matching(df, _GROUPS)
    values = _matching(df, _SIGNALS + _VALUES)
    if len(group_cols) != 1 or len(values) != 1:
        md.append("- Need one unambiguous group and one measurement column; test skipped.")
        return [], md
    group_col, value_col = group_cols[0], values[0]
    groups = df[group_col].astype("string").str.strip().replace("", pd.NA)
    if _matching(df, _SUMMARY_ERRORS) or groups.dropna().is_unique:
        if not groups.dropna().is_unique:
            md.append("- Multiple summary rows per group; individual comparisons skipped.")
            return [], md
        if _matching(df, _RAW_P + _ADJUSTED_P):
            return _summarize_tests(df, path, kind, md, group_col, value_col, signed=False)
        md.append("- No independent replicates identified in summary data; group test skipped.")
        return [], md
    for column in _matching(df, _SAMPLES):
        ids = df[column].astype("string").str.strip().replace("", pd.NA)
        if ids.isna().any() or ids.duplicated().any():
            md.append(f"- Missing or repeated {column}; independent-sample test skipped.")
            return [], md
    measurements = _finite(df[value_col])
    valid = groups.notna() & measurements.notna()
    md.append(
        f"- Group: {group_col}; measurement: {value_col}. Assumes independent rows. "
        f"Excluded {int((~valid).sum())} missing or invalid rows."
    )
    samples = {}
    for label, group in measurements[valid].groupby(groups[valid], sort=False):
        md.append(f"- {label}: n={len(group)}, median={group.median():.4g}")
        if len(group) >= 2:
            samples[label] = group.to_numpy(dtype=float)
    if len(samples) < 2:
        md.append("- Fewer than two groups with n>=2; test skipped.")
        return [], md

    from scipy.stats import mannwhitneyu

    results = []
    for g1, g2 in combinations(samples, 2):
        stat = mannwhitneyu(samples[g1], samples[g2], alternative="two-sided")
        results.append((g1, g2, float(stat.statistic), float(stat.pvalue)))
    adjusted = _benjamini_hochberg([r[3] for r in results])
    md.append(f"- Two-sided Mann-Whitney U on {value_col}; BH across {len(results)} comparisons:")
    rows = []
    for (g1, g2, statistic, pval), adj in zip(results, adjusted, strict=True):
        md.append(f"    - {g1} vs {g2}: U={statistic:.3f}, p={pval:.3g}, padj={adj:.3g}")
        rows.append(ConsensusRow(
            table_path=path,
            table_kind=kind,
            entity=f"{g1}_vs_{g2}",
            effect_name=f"MannWhitneyU({value_col})",
            effect_value=statistic,
            p_value=pval,
            p_adjusted=adj,
            hit=adj <= 0.05,
            notes=f"n1={len(samples[g1])}; n2={len(samples[g2])}; two-sided; BH within input file",
        ))
    return rows, md


# ---------------------------------------------------------------------------
# Screen z-score
# ---------------------------------------------------------------------------


def _screen_analysis(df: pd.DataFrame, path: str, kind: str) -> tuple[list[ConsensusRow], list[str]]:
    keys = _detect_key_columns(df)
    entity_col = keys.get("entity_column")
    z_cols = _matching(df, ("zscore",))
    candidate_cols = z_cols or _matching(df, _SCORES + _SIGNED_EFFECTS + _VALUES)
    md = ["", "## Finch-like Screen Interpretation", ""]
    rows: list[ConsensusRow] = []
    if len(candidate_cols) != 1:
        md.append("- Need one unambiguous effect or score column; z-score hit list skipped.")
        return rows, md

    effect_col = candidate_cols[0]
    work = df.copy()
    work[effect_col] = _finite(work[effect_col])
    if _label(effect_col) == "zscore":
        work["_z"] = work[effect_col]
        md.append(f"- Using supplied {effect_col} without re-standardizing.")
    else:
        mean = work[effect_col].mean()
        std = work[effect_col].std(ddof=0)
        if pd.isna(std) or std == 0 or not math.isfinite(std):
            md.append("- Missing or zero variance on effect column; cannot compute z-scores.")
            return rows, md
        work["_z"] = (work[effect_col] - mean) / std
        md.append(f"- Within-file {effect_col}: mean={mean:.3g}, std={std:.3g} (ddof=0).")
    threshold = 2.0
    if entity_col:
        work = work[work[entity_col].astype("string").str.strip().replace("", pd.NA).notna()]
    hits = work[work["_z"].abs() >= threshold]
    md.append(
        f"- {len(hits)} rows with |z|>={threshold:.1f}; heuristic only, not a significance test."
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
                    notes=f"heuristic |z|={abs(row['_z']):.2f}",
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
        raise ValueError(f"Cannot read FCS data: {path}. Check the file and install flowio or fcsparser.")
    if not df.columns.is_unique:
        raise ValueError(f"Duplicate channel labels in FCS file: {path}")
    df = df.replace([math.inf, -math.inf], math.nan)
    analysis.markdown_sections.append("- Descriptive statistics only; no hit or positivity calls.")
    analysis.markdown_sections.append(f"- Shape: {df.shape[0]} events x {df.shape[1]} channels")
    analysis.markdown_sections.append("- Channels: " + ", ".join(map(str, df.columns)))
    summary = df.describe().transpose().reset_index().rename(columns={"index": "channel"})
    analysis.markdown_sections.append("")
    analysis.markdown_sections.append("## Channel summary")
    analysis.markdown_sections.append("")
    analysis.markdown_sections.append(_frame_to_markdown(summary))
    for channel in df.columns:
        observations = df[channel].dropna()
        if observations.empty:
            continue
        analysis.rows.append(
            ConsensusRow(
                table_path=str(path),
                table_kind="raw flow cytometry (FCS)",
                entity=str(channel),
                effect_name="median_intensity",
                effect_value=float(observations.median()),
                notes="descriptive only",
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
        import numpy as np

        channels = []
        for i in range(1, fcs.channel_count + 1):
            metadata = fcs.channels.get(i) or fcs.channels.get(str(i), {})
            channels.append(metadata.get("pnn") or metadata.get("PnN") or f"ch{i}")
        events = np.asarray(fcs.events).reshape(-1, fcs.channel_count)
        return pd.DataFrame(events, columns=channels)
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
    if not pvals:
        return []
    from scipy.stats import false_discovery_control

    # Integer-only input (e.g. 0, 1) breaks in-place scaling in some SciPy versions.
    return false_discovery_control([float(p) for p in pvals], method="bh").tolist()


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
