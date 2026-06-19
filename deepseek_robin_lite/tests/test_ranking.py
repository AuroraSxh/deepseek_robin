"""Tests for pairwise ranking output schema (P0-3)."""

from __future__ import annotations

import csv
from pathlib import Path

import deepseek_robin_lite.ranking as ranking
from deepseek_robin_lite.configuration import DeepSeekSettings


class _FakeClient:
    """Stand-in for the OpenAI client; never called because dry runs supply responses."""


def test_run_pairwise_ranking_writes_robin_aligned_columns(tmp_path, monkeypatch):
    settings = DeepSeekSettings(dry_run=True, max_concurrent_requests=1, cache_enabled=False)
    items = [
        {"name": "alpha"},
        {"name": "beta"},
        {"name": "gamma"},
    ]

    def fake_call_deepseek_many(client, settings, prompts, dry):
        # Always pick A so we can predict outputs.
        responses = []
        for prompt in prompts:
            responses.append(
                '{"winner": "A", "analysis": "stub", "reasoning": "stub", '
                '"winner_name": "alpha", "loser_name": "beta"}'
            )
        return responses

    monkeypatch.setattr(ranking, "call_deepseek_many", fake_call_deepseek_many)

    run_dir = tmp_path
    (run_dir / "rankings").mkdir()
    (run_dir / "prompts").mkdir()

    ranking.run_pairwise_ranking(
        items=items,
        settings=settings,
        client=_FakeClient(),
        run_dir=run_dir,
        prompt_builder=lambda left, right: f"prompt for {left['name']} vs {right['name']}",
        item_name_key="name",
        output_prefix="candidate",
        n_games=3,
        resume_existing=False,
    )
    csv_path = run_dir / "rankings" / "candidate_pairwise_results.csv"
    assert csv_path.exists()
    with csv_path.open(encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
    assert rows, "expected pairwise rows"
    for row in rows:
        for column in (
            "pair_index",
            "pair_ids",
            "Winner",
            "Loser",
            "Analysis",
            "Reasoning",
            "input_hypo_1",
            "input_hypo_2",
        ):
            assert column in row, f"missing Robin-aligned column: {column}"
        assert row["pair_ids"] == f"{row['left_id']}|{row['right_id']}"


def test_compatibility_csv_includes_ranked_therapeutic_alias(tmp_path, monkeypatch):
    settings = DeepSeekSettings(dry_run=True, max_concurrent_requests=1, cache_enabled=False)
    items = [
        {"name": f"item_{i}", "candidate": f"item_{i}", "hypothesis": f"hyp {i}", "falcon_report": f"Falcon report {i}"}
        for i in range(3)
    ]

    def fake_call_deepseek_many(client, settings, prompts, dry):
        return [
            '{"winner": "A", "analysis": "stub", "reasoning": "stub", '
            '"winner_name": "a", "loser_name": "b"}'
            for _ in prompts
        ]

    monkeypatch.setattr(ranking, "call_deepseek_many", fake_call_deepseek_many)
    run_dir = tmp_path
    (run_dir / "rankings").mkdir()
    (run_dir / "prompts").mkdir()

    ranking.run_pairwise_ranking(
        items=items,
        settings=settings,
        client=_FakeClient(),
        run_dir=run_dir,
        prompt_builder=lambda left, right: "prompt",
        item_name_key="candidate",
        output_prefix="candidate",
        n_games=3,
        resume_existing=False,
    )

    # Robin-aligned per-pair CSVs.
    per_pair = run_dir / "therapeutic_candidate_ranking_results.csv"
    assert per_pair.exists()
    with per_pair.open() as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
    assert rows and {"Winner", "Loser", "Analysis", "Reasoning", "pair_index", "pair_ids", "input_hypo_1", "input_hypo_2"} <= set(rows[0])

    # Robin-aligned per-rank summary CSV.
    per_rank = run_dir / "ranked_therapeutic_candidates.csv"
    assert per_rank.exists()
    with per_rank.open() as handle:
        reader = csv.DictReader(handle)
        rank_rows = list(reader)
    assert rank_rows and list(rank_rows[0].keys()) == ["hypothesis", "answer", "index", "strength_score"]
    # ``answer`` should prefer the Falcon report when available.
    assert any("Falcon report" in r["answer"] for r in rank_rows)
