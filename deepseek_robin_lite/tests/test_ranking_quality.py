"""Offline ranking checks with synthetic items and scripted votes."""

import csv
import json
from collections import Counter

import pytest

from deepseek_robin_lite import ranking
from deepseek_robin_lite.configuration import DeepSeekSettings


def _rows(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _audit(path):
    return json.loads((path / "rankings/candidate_pairwise_audit.json").read_text())


def _run(path, count=3, budget=3, seed=23, model="deepseek", name="item", dry=True):
    return ranking.run_pairwise_ranking(
        items=[{"candidate": f"{name}-{i}"} for i in range(count)],
        settings=DeepSeekSettings(dry_run=dry, cache_enabled=False, seed=seed, model=model),
        client=None,
        run_dir=path,
        prompt_builder=lambda a, b: f"{a['candidate']} vs {b['candidate']}",
        item_name_key="candidate",
        output_prefix="candidate",
        n_games=budget,
        resume_existing=True,
    )


@pytest.mark.parametrize("n", range(2, 16))
def test_sampling_balances_sides_and_covers_items(n):
    total = n * (n - 1) // 2
    for budget in range(total + 1):
        pairs = ranking.uniformly_random_pairs(n, 5, budget)
        assert pairs == ranking.uniformly_random_pairs(n, 5, budget)
        assert len(pairs) == len({frozenset(pair) for pair in pairs}) == budget
        assert all(a != b for a, b in pairs)
        left = Counter(a for a, _ in pairs)
        right = Counter(b for _, b in pairs)
        assert all(abs(left[i] - right[i]) <= 1 for i in range(n))
        assert len(left + right) == min(2 * budget, n)
        if budget >= n - 1:
            connected = {0}
            for _ in range(n):
                for a, b in pairs:
                    if a in connected or b in connected:
                        connected.update((a, b))
            assert len(connected) == n


def test_pair_data_matches_its_own_prompt_and_respects_seed(tmp_path):
    _run(tmp_path, count=8, budget=20)
    rows = _rows(tmp_path / "rankings/candidate_pairwise_results.csv")
    assert _audit(tmp_path)["seed"] == 23
    assert _audit(tmp_path)["dry_run"]
    assert [(int(row["left_id"]), int(row["right_id"])) for row in rows] == (
        ranking.uniformly_random_pairs(8, seed=23, n_games=20)
    )
    for row in rows:
        assert json.loads(row["input_hypo_1"])["candidate"] == f"item-{row['left_id']}"
        assert json.loads(row["input_hypo_2"])["candidate"] == f"item-{row['right_id']}"
        assert row["Winner"] == f"item-{row['winner_id']}"
        assert row["Loser"] == f"item-{row['loser_id']}"
    _run(tmp_path, count=8, budget=20, seed=0)
    updated = _rows(tmp_path / "rankings/candidate_pairwise_results.csv")
    assert [row["pair_ids"] for row in rows] != [row["pair_ids"] for row in updated]


@pytest.mark.parametrize(
    "invalid",
    [
        '{"winner":"A", "reasoning":"cut o',
        '{"winner":"B","winner":"A"}',
        '{"winner":"tie"}',
        '["A"]',
        '[DeepSeek failure] {"winner":"A"}',
        "",
    ],
)
def test_invalid_votes_never_create_a_leader(tmp_path, monkeypatch, invalid):
    monkeypatch.setattr(ranking, "call_deepseek_many", lambda *_args: [invalid] * 3)
    text = _run(tmp_path)
    assert "No global ranking" in text
    assert _audit(tmp_path)["valid_pairs"] == 0
    assert len(_rows(tmp_path / "rankings/candidate_pairwise_errors.csv")) == 3
    assert not _rows(tmp_path / "ranked_therapeutic_candidates.csv")


@pytest.mark.parametrize(("count", "budget"), [(1, 1), (2, 0), (4, 2), (6, 2)])
def test_no_spurious_rank_for_disconnected_or_empty_graph(tmp_path, count, budget):
    text = _run(tmp_path, count=count, budget=budget)
    assert "No global ranking" in text
    assert not _audit(tmp_path)["global_ranking"]
    assert not _rows(tmp_path / "ranked_therapeutic_candidates.csv")
    for i in range(count):
        assert f"item-{i}" in text


def test_resume_retries_only_bad_votes_until_inputs_change(tmp_path, monkeypatch):
    calls = []

    def vote(_client, _settings, prompts, dry):
        calls.append(len(prompts))
        return ['{"winner":"A"}', "not JSON", '{"winner":"B"}'] if len(calls) == 1 else dry

    monkeypatch.setattr(ranking, "call_deepseek_many", vote)
    _run(tmp_path)
    assert _audit(tmp_path)["valid_pairs"] == 2
    assert len(_rows(tmp_path / "ranked_therapeutic_candidates.csv")) == 3
    _run(tmp_path)
    assert _audit(tmp_path)["valid_pairs"] == 3
    assert _audit(tmp_path)["reused_pairs"] == 2
    assert not _rows(tmp_path / "rankings/candidate_pairwise_errors.csv")
    _run(tmp_path)
    assert calls == [3, 1]
    raw = next((tmp_path / "rankings/candidate_pairwise_raw").glob("*.json"))
    raw.write_text('{"winner":"B", "analysis":"tampered"}')
    _run(tmp_path)
    _run(tmp_path, name="changed")
    _run(tmp_path, name="changed", model="glm")
    _run(tmp_path, name="changed", model="glm", dry=False)
    assert calls == [3, 1, 1, 3, 3, 3]


def test_solver_fallback_and_ties_are_explicit(tmp_path, monkeypatch):
    monkeypatch.setattr(ranking, "choix", None)
    text = _run(tmp_path)
    assert "smoothed_win_margin" in text
    assert _audit(tmp_path)["winner_sides"] == {"A": 3, "B": 0}
    assert sum(line.startswith("| 1 |") for line in text.splitlines()) == 3
    assert "same side" in text


def test_partial_batch_and_conflicting_name_do_not_create_votes(tmp_path, monkeypatch):
    def vote(_client, _settings, prompts, _dry):
        left_name = prompts[1].split(" vs ")[0]
        return ['{"winner":"A"}', json.dumps({"winner": "B", "winner_name": left_name})]

    monkeypatch.setattr(ranking, "call_deepseek_many", vote)
    text = _run(tmp_path)
    assert "No global ranking" in text
    assert _audit(tmp_path)["valid_pairs"] == 1
    assert _audit(tmp_path)["invalid_pairs"] == 2


def test_nonfinite_solver_result_is_rejected(tmp_path, monkeypatch):
    class FailedSolver:
        @staticmethod
        def ilsr_pairwise(n, _games, alpha):
            assert alpha == 0.1
            return [float("nan")] * n

    monkeypatch.setattr(ranking, "choix", FailedSolver)
    _run(tmp_path)
    assert _audit(tmp_path)["method"] == "smoothed_win_margin"
    rows = _rows(tmp_path / "ranked_therapeutic_candidates.csv")
    assert all(row["strength_score"] == "0.000000" for row in rows)


def test_transitive_preferences_recover_same_order_across_seeds(tmp_path, monkeypatch):
    def vote(_client, _settings, prompts, _dry):
        responses = []
        for prompt in prompts:
            a, b = prompt.split(" vs ")
            winner = "A" if a > b else "B"
            responses.append(json.dumps({"winner": winner, "winner_name": max(a, b)}))
        return responses

    monkeypatch.setattr(ranking, "call_deepseek_many", vote)
    for seed in (0, 42, 621):
        _run(tmp_path, count=8, budget=99, seed=seed)
        rows = _rows(tmp_path / "ranked_therapeutic_candidates.csv")
        assert [int(row["index"]) for row in rows] == list(reversed(range(8)))
        assert _audit(tmp_path)["valid_pairs"] == 28
