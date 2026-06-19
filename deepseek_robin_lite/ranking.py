"""Pairwise ranking utilities inspired by Robin's comparison stage."""

from __future__ import annotations

import csv
import itertools
import json
import random
from pathlib import Path
from typing import Callable

try:
    import choix
except ImportError:  # pragma: no cover
    choix = None

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings
from deepseek_robin_lite.llm import call_deepseek_many
from deepseek_robin_lite.utils import extract_json_payload, write_text


def uniformly_random_pairs(
    n_items: int,
    seed: int = 621,
    n_games: int | None = None,
) -> list[tuple[int, int]]:
    if n_items < 2:
        return []
    max_games = n_items * (n_items - 1) // 2
    if n_games is None:
        n_games = min(300, max_games)
    n_games = min(max(n_games, 1), max_games)
    pairs = list(itertools.combinations(range(n_items), 2))
    random.Random(seed).shuffle(pairs)
    return pairs[:n_games]


def _score_pairwise_games(n_items: int, games: list[tuple[int, int]]) -> list[float]:
    if not games:
        return [0.0] * n_items
    if choix is not None:
        try:
            return list(choix.ilsr_pairwise(n_items, games, alpha=0.1))
        except Exception:
            pass
    wins = [0] * n_items
    losses = [0] * n_items
    for winner, loser in games:
        wins[winner] += 1
        losses[loser] += 1
    return [wins[i] - losses[i] for i in range(n_items)]


def run_pairwise_ranking(
    *,
    items: list[dict[str, str]],
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir: Path,
    prompt_builder: Callable[[dict[str, str], dict[str, str]], str],
    item_name_key: str,
    output_prefix: str,
    n_games: int | None,
    resume_existing: bool,
) -> str:
    pairs = uniformly_random_pairs(len(items), n_games=n_games)
    ranking_csv = run_dir / "rankings" / f"{output_prefix}_pairwise_results.csv"
    error_csv = run_dir / "rankings" / f"{output_prefix}_pairwise_errors.csv"
    ranking_md = run_dir / "rankings" / f"{output_prefix}_ranked.md"
    prompt_dir = run_dir / "prompts" / f"{output_prefix}_pairwise"
    raw_dir = run_dir / "rankings" / f"{output_prefix}_pairwise_raw"
    prompt_dir.mkdir(exist_ok=True)
    raw_dir.mkdir(exist_ok=True)

    rows: list[dict[str, str | int]] = []
    errors: list[dict[str, str | int]] = []
    games: list[tuple[int, int]] = []

    if resume_existing and ranking_csv.exists() and ranking_csv.stat().st_size > 0:
        with ranking_csv.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                rows.append(row)
                games.append((int(row["winner_id"]), int(row["loser_id"])))
    else:
        pending_pairs: list[tuple[int, int, int]] = []
        pending_prompts: list[str] = []
        pending_dry: list[str] = []
        for idx, (left_id, right_id) in enumerate(pairs):
            left = items[left_id]
            right = items[right_id]
            prompt = prompt_builder(left, right)
            write_text(prompt_dir / f"comparison_{idx + 1:03d}_{left_id}_vs_{right_id}.md", prompt)
            dry = json.dumps(
                {
                    "winner": "A",
                    "analysis": "Dry-run comparison.",
                    "reasoning": f"Dry-run selected item {left_id}.",
                    "winner_name": left.get(item_name_key, f"item {left_id}"),
                    "loser_name": right.get(item_name_key, f"item {right_id}"),
                }
            )
            pending_pairs.append((idx, left_id, right_id))
            pending_prompts.append(prompt)
            pending_dry.append(dry)

        result_texts = call_deepseek_many(client, settings, pending_prompts, pending_dry)
        for (idx, left_id, right_id), result_text in zip(pending_pairs, result_texts, strict=True):
            write_text(raw_dir / f"comparison_{idx + 1:03d}_{left_id}_vs_{right_id}.json", result_text)
            try:
                payload = extract_json_payload(result_text)
            except ValueError as exc:
                errors.append(
                    {
                        "pair_index": idx,
                        "left_id": left_id,
                        "right_id": right_id,
                        "error": str(exc),
                        "raw_response": result_text,
                    }
                )
                continue
            if not isinstance(payload, dict):
                errors.append(
                    {
                        "pair_index": idx,
                        "left_id": left_id,
                        "right_id": right_id,
                        "error": f"Pairwise response was not a JSON object: {payload}",
                        "raw_response": result_text,
                    }
                )
                continue
            winner_side = str(payload.get("winner", "")).strip().upper()
            if winner_side not in {"A", "B"}:
                errors.append(
                    {
                        "pair_index": idx,
                        "left_id": left_id,
                        "right_id": right_id,
                        "error": f"Invalid winner value: {payload.get('winner', '')}",
                        "raw_response": result_text,
                    }
                )
                continue
            if winner_side == "B":
                winner_id, loser_id = right_id, left_id
            else:
                winner_id, loser_id = left_id, right_id
            games.append((winner_id, loser_id))
            rows.append(
                {
                    "pair_index": idx,
                    "pair_ids": f"{left_id}|{right_id}",
                    "left_id": left_id,
                    "right_id": right_id,
                    "winner_id": winner_id,
                    "loser_id": loser_id,
                    "Winner": items[winner_id].get(item_name_key, ""),
                    "Loser": items[loser_id].get(item_name_key, ""),
                    "winner": items[winner_id].get(item_name_key, ""),
                    "loser": items[loser_id].get(item_name_key, ""),
                    "Analysis": str(payload.get("analysis", "")),
                    "Reasoning": str(payload.get("reasoning", "")),
                    "analysis": str(payload.get("analysis", "")),
                    "reasoning": str(payload.get("reasoning", "")),
                    "input_hypo_1": json.dumps(left, ensure_ascii=False),
                    "input_hypo_2": json.dumps(right, ensure_ascii=False),
                    "raw_response_path": str(raw_dir / f"comparison_{idx + 1:03d}_{left_id}_vs_{right_id}.json"),
                }
            )

        with ranking_csv.open("w", encoding="utf-8", newline="") as handle:
            fieldnames = [
                "pair_index",
                "pair_ids",
                "left_id",
                "right_id",
                "winner_id",
                "loser_id",
                "Winner",
                "Loser",
                "winner",
                "loser",
                "Analysis",
                "Reasoning",
                "analysis",
                "reasoning",
                "input_hypo_1",
                "input_hypo_2",
                "raw_response_path",
            ]
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        if errors:
            with error_csv.open("w", encoding="utf-8", newline="") as handle:
                fieldnames = ["pair_index", "left_id", "right_id", "error", "raw_response"]
                writer = csv.DictWriter(handle, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(errors)

    scores = _score_pairwise_games(len(items), games)
    ranked = sorted(
        enumerate(items),
        key=lambda item: scores[item[0]],
        reverse=True,
    )
    lines = [
        f"# {output_prefix.replace('_', ' ').title()} Pairwise Ranking",
        "",
        "| rank | id | score | item |",
        "|---:|---:|---:|---|",
    ]
    for rank, (item_id, item) in enumerate(ranked, start=1):
        lines.append(
            f"| {rank} | {item_id} | {scores[item_id]:.4f} | {item.get(item_name_key, '')} |"
        )
    text = "\n".join(lines) + "\n"
    write_text(ranking_md, text)
    # Robin-aligned outputs:
    # - ``<prefix>_ranking_results.csv`` (+ Robin aliases) hold the per-pair
    #   comparison rows (Winner/Loser/Analysis/Reasoning/...).
    # - ``ranked_therapeutic_candidates.csv`` holds the per-rank summary using
    #   Robin's exact columns (hypothesis, answer, index, strength_score).
    pair_aliases: list[Path] = [run_dir / f"{output_prefix}_ranking_results.csv"]
    rank_aliases: list[Path] = []
    if output_prefix == "candidate":
        pair_aliases.append(run_dir / "therapeutic_candidate_ranking_results.csv")
        rank_aliases.append(run_dir / "ranked_therapeutic_candidates.csv")
    elif output_prefix == "candidate_experimental":
        pair_aliases.append(run_dir / "therapeutic_candidate_ranking_results_experimental.csv")
        rank_aliases.append(run_dir / "ranked_therapeutic_candidates_experimental.csv")
    elif output_prefix == "assay":
        pair_aliases.append(run_dir / "experimental_assay_ranking_results.csv")
    elif output_prefix == "assay_experimental":
        pair_aliases.append(run_dir / "experimental_assay_ranking_results_experimental.csv")

    for pair_path in pair_aliases:
        _write_pairwise_csv(pair_path, rows)
    for rank_path in rank_aliases:
        _write_robin_per_rank_csv(rank_path, ranked, scores)
    return text


def _write_pairwise_csv(output_path: Path, rows: list[dict[str, object]]) -> None:
    """Write per-pair comparison rows to a Robin-aligned CSV."""

    fieldnames = [
        "Winner",
        "Loser",
        "Analysis",
        "Reasoning",
        "pair_index",
        "pair_ids",
        "input_hypo_1",
        "input_hypo_2",
    ]
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _write_robin_per_rank_csv(
    output_path: Path,
    ranked: list[tuple[int, dict[str, str]]],
    scores: list[float],
) -> None:
    """Write the per-rank summary using Robin's column set.

    Columns: ``hypothesis, answer, index, strength_score``.
    ``hypothesis`` is the candidate's pithy hypothesis line; ``answer`` is the
    full Falcon detailed report (with References) when available, falling back
    to ``detailed_report`` from the lighter candidate-detail prompt.
    """

    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["hypothesis", "answer", "index", "strength_score"],
            extrasaction="ignore",
        )
        writer.writeheader()
        for rank, (item_id, item) in enumerate(ranked, start=1):
            hypothesis_text = (
                item.get("candidate")
                or item.get("strategy_name")
                or item.get("hypothesis")
                or item.get("hypothesis_tested")
                or ""
            )
            answer_text = (
                item.get("falcon_report")
                or item.get("detailed_report")
                or item.get("hypothesis")
                or ""
            )
            writer.writerow(
                {
                    "hypothesis": hypothesis_text,
                    "answer": answer_text,
                    "index": item_id,
                    "strength_score": f"{scores[item_id]:.6f}",
                }
            )
