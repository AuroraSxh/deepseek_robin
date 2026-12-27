"""Regression tests for local table summaries, using only synthetic inputs."""

from __future__ import annotations

import hashlib
import json

import pandas as pd
import pytest

from deepseek_robin_lite import data_analysis as data
from deepseek_robin_lite.configuration import RobinLiteConfiguration


def test_bh_preserves_order_ties_and_non_hits():
    assert data._benjamini_hochberg([]) == []
    assert data._benjamini_hochberg([0, 1]) == [0.0, 1.0]
    assert data._benjamini_hochberg([0.3, 0.001, 0.8]) == pytest.approx([0.45, 0.003, 0.8])
    assert data._benjamini_hochberg([0.2, 0.2, 1.0]) == pytest.approx([0.3, 0.3, 1.0])
    with pytest.raises(ValueError):
        data._benjamini_hochberg([-0.1, 0.2])


def test_raw_p_corrected_before_filtering_missing_effects(tmp_path):
    path = tmp_path / "measurements.tsv"
    path.write_text(
        "gene_id\tlog2FoldChange\tpvalue\n"
        "001\t1.5\t0.01\n002\t-2\t0.04\n003\t\t0.5\n004\t1\t0.9\n"
    )
    result = data.analyze_table(path)
    hits = [r for r in result.rows if r.hit]
    assert [(r.entity, r.p_value, r.p_adjusted) for r in hits] == [("001", 0.01, 0.04)]
    assert "BH" in data.render_markdown(result)


def test_adjusted_p_precedence_and_invalid_inputs(tmp_path):
    path = tmp_path / "data.csv"
    path.write_text(
        "gene_symbol,logFC,p.value,adj.P.Val\n"
        "A,1,0.001,0.7\nB,-1,0.02,0.04\nC,2,0.001,-1\n"
        "D,inf,0.003,0.02\nE,1,0.001,\n,1,0.001,0.05\n"
    )
    result = data.analyze_table(path)
    assert [(r.entity, r.direction) for r in result.rows if r.hit] == [("B", "down")]
    assert "excluded" in data.render_markdown(result).lower()


def test_measurement_is_not_p_value_and_nonfinite_observations_excluded(tmp_path):
    path = tmp_path / "groups.csv"
    path.write_text(
        "subgroup_code,group,p_value,mfi\n"
        "x,A,0.25,1\nx,A,0.25,2\nx,A,0.25,inf\nx,B,0.25,4\nx,B,0.25,5\n"
    )
    result = data.analyze_table(path)
    assert len(result.rows) == 1
    record = result.rows[0]
    assert record.entity == "A_vs_B"
    assert record.effect_name == "MannWhitneyU(mfi)"
    assert record.effect_value == 0
    assert record.p_adjusted == pytest.approx(1 / 3)
    assert not record.hit
    assert "n=2" in data.render_markdown(result)


@pytest.mark.parametrize(
    ("header", "rows"),
    [
        ("group,condition,mfi", "A,X,1\nA,Y,2\nB,X,3\nB,Y,4\n"),
        ("group,sample_id,mfi", "A,X,1\nA,Y,2\nB,X,3\nB,Y,4\n"),
        ("group,mfi,percent_positive", "A,1,4\nA,2,4\nB,3,5\nB,4,5\n"),
    ],
)
def test_ambiguous_groups_repeated_samples_or_multiple_outcomes_not_pooled(
    tmp_path, header, rows
):
    path = tmp_path / "groups.csv"
    path.write_text(header + "\n" + rows)
    result = data.analyze_table(path)
    assert result.rows == []
    assert "skipped" in data.render_markdown(result).lower()


def test_precomputed_summary_not_retested_as_independent_samples(tmp_path):
    path = tmp_path / "summary.csv"
    path.write_text(
        "treatment,mean_intensity,std_error,p_val,adj_p_val\n"
        "A,0.5,0.1,0.01,0.08\nB,0.3,0.1,0.005,0.04\n"
    )
    result = data.analyze_table(path)
    assert "flow" in result.table_kind
    assert [r.entity for r in result.rows if r.hit] == ["B"]
    assert all(r.direction == "" for r in result.rows)
    assert all(r.effect_name == "mean_intensity" for r in result.rows)


def test_supplied_z_scores_not_rescaled(tmp_path):
    path = tmp_path / "scores.csv"
    path.write_text("compound,effect,z_score\nA,1,-2.3\nB,1,0.1\nC,1,2.2\nD,1,inf\n")
    result = data.analyze_table(path)
    assert [(r.entity, r.direction) for r in result.rows] == [("A", "down"), ("C", "up")]
    assert "heuristic" in data.render_markdown(result).lower()


@pytest.mark.parametrize("column", ["p_value", "adj_p"])
def test_booleans_are_not_probability_values(tmp_path, column):
    path = tmp_path / "data.csv"
    path.write_text(f"gene,logFC,{column}\nA,1,False\nB,-1,True\n")
    assert not data.analyze_table(path).rows


@pytest.mark.parametrize(
    "content", ["", "group,mfi\n", "group,mfi,mfi\nA,1,2\n", "a,b\n1,2,3\n", "a;b\n1;2\n"]
)
def test_unusable_input_fails_explicitly(tmp_path, content):
    path = tmp_path / "bad.csv"
    path.write_text(content)
    with pytest.raises(ValueError):
        data.analyze_table(path)


def test_raw_measurements_descriptive_only(tmp_path, monkeypatch):
    path = tmp_path / "raw.fcs"
    monkeypatch.setattr(data, "_read_fcs", lambda _: pd.DataFrame({"x": [1, 2, 3, 100]}))
    result = data.analyze_table(path)
    assert result.rows[0].effect_value == 2.5
    assert not result.rows[0].hit
    assert "descriptive" in data.render_markdown(result).lower()
    monkeypatch.setattr(data, "_read_fcs", lambda _: None)
    with pytest.raises(ValueError, match="FCS"):
        data.analyze_table(path)


def test_optional_flat_event_reader_reconstructs_rows(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    raw = SimpleNamespace(
        channels={1: {"pnn": "x"}, 2: {"pnn": "y"}},
        channel_count=2,
        events=[1, 9, 3, 11],
    )
    monkeypatch.setitem(sys.modules, "fcsparser", None)
    monkeypatch.setitem(sys.modules, "flowio", SimpleNamespace(FlowData=lambda _: raw))
    result = data.analyze_table(tmp_path / "flat.fcs")
    assert [(r.entity, r.effect_value) for r in result.rows] == [("x", 2), ("y", 10)]


def test_same_named_files_keep_summaries_rows_and_content_hashes(tmp_path):
    paths = [tmp_path / name / "input.csv" for name in ("a", "b")]
    for index, path in enumerate(paths):
        path.parent.mkdir()
        path.write_text(f"group,mfi\nA,{index}\nB,3\n")
    config = RobinLiteConfiguration(question_goal="review", data_file_paths=list(map(str, paths)))
    data.analyze_data_files(config, tmp_path)
    out = tmp_path / "data_analysis"
    assert len(list(out.glob("*_summary.md"))) == 2
    assert len(list(out.glob("*/flow_results/flow_results_*.csv"))) == 4
    sidecar = json.loads(next(out.glob("results_*.json")).read_text())
    assert [a["sha256"] for a in sidecar["analyses"]] == [
        hashlib.sha256(path.read_bytes()).hexdigest() for path in paths
    ]
