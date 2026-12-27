"""Pairwise ranking utilities inspired by Robin's comparison stage."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

try:
    import choix
except ImportError:  # pragma: no cover
    choix = None

from openai import OpenAI

from deepseek_robin_lite.configuration import DeepSeekSettings
from deepseek_robin_lite.llm import _cache_path, call_deepseek_many
from deepseek_robin_lite.utils import write_text

MIN_PAIR_SIZE = 2
MIN_SIDE_WARNING = 3


def uniformly_random_pairs(
    n_items: int,
    seed: int = 621,
    n_games: int | None = None,
) -> list[tuple[int, int]]:
    """Sample without replacement, balancing side exposure under a fixed budget.

    Permute item IDs, then walk directed rings by increasing offset. A full
    ring gives each item one A and one B; any prefix differs by at most one.
    The first ring visits disjoint pairs first, then links them into a path.
    """
    if n_items < MIN_PAIR_SIZE or (n_games is not None and n_games <= 0):
        return []
    rng = random.Random(seed)
    order = list(range(n_items))
    rng.shuffle(order)
    budget = 300 if n_games is None else n_games
    pairs = []
    for offset in range(1, n_items // 2 + 1):
        if 2 * offset == n_items:
            # Diametrically opposed pairs occur twice on an even-sized ring.
            starts = range(offset)
        elif offset == 1:
            starts = [*range(0, n_items, 2), *range(1, n_items, 2)]
        else:
            starts = rng.sample(range(n_items), n_items)
        for i in starts:
            pairs.append((order[i], order[(i + offset) % n_items]))
            if len(pairs) == budget:
                return pairs
    return pairs


def _score_pairwise_games(n_items: int, games: list[tuple[int, int]]) -> tuple[list[float], str]:
    if choix is not None:
        try:
            scores = choix.ilsr_pairwise(n_items, games, alpha=0.1)
            if len(scores) == n_items and all(map(math.isfinite, scores)):
                return [
                    round(float(score), 6) for score in scores
                ], "choix.ilsr_pairwise(alpha=0.1)"
        except (ArithmeticError, ValueError, RuntimeError):
            pass
    wins = Counter(w for w, _ in games)
    losses = Counter(loser for _, loser in games)
    return [
        round((wins[i] - losses[i]) / (wins[i] + losses[i] + 2), 6) for i in range(n_items)
    ], "smoothed_win_margin"


def _component_count(n_items: int, games: list[tuple[int, int]]) -> int:
    neighbors = [set() for _ in range(n_items)]
    for a, b in games:
        neighbors[a].add(b)
        neighbors[b].add(a)
    unseen = set(range(n_items))
    count = 0
    while unseen:
        count += 1
        stack = [unseen.pop()]
        while stack:
            others = neighbors[stack.pop()] & unseen
            unseen.difference_update(others)
            stack.extend(others)
    return count


def _parse_vote(text: str, left: str, right: str) -> dict:
    """Never let JSON repair manufacture a vote from a partial model response."""

    def unique_keys(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON keys")
        return obj

    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].removeprefix("json").strip()
    payload = json.loads(text, object_pairs_hook=unique_keys)
    if not isinstance(payload, dict):
        raise TypeError("Expected a JSON object")
    side = str(payload.get("winner", "")).strip().upper()
    if side not in {"A", "B"}:
        raise ValueError("Expected a winner of A or B")
    left = str(left).strip().casefold()
    right = str(right).strip().casefold()
    winner, loser = (left, right) if side == "A" else (right, left)
    for field, opposite in (("winner_name", loser), ("loser_name", winner)):
        name = str(payload.get(field, "")).strip().casefold()
        if name and winner != loser and name == opposite:
            raise ValueError(f"{field} contradicts winner side")
    payload["winner"] = side
    return payload


def _previous_votes(path: Path, resume: bool) -> dict:
    if resume and path.is_file():
        try:
            audit = json.loads(path.read_text(encoding="utf-8"))
            return {row["request"]: row for row in audit["votes"] if isinstance(row, dict)}
        except (KeyError, TypeError, ValueError, OSError):
            pass
    return {}


def _collect_votes(
    pairs: list[tuple[int, int]],
    items: list[dict[str, str]],
    settings: DeepSeekSettings,
    client: OpenAI,
    prompt_builder: Callable[[dict[str, str], dict[str, str]], str],
    raw_dir: Path,
    prompt_dir: Path,
    previous: dict,
) -> tuple[list[dict], dict[int, str], int]:
    pending = {False: [], True: []}
    responses = {}
    votes = []
    for idx, (a, b) in enumerate(pairs):
        prompt = prompt_builder(items[a], items[b])
        stem = f"comparison_{idx + 1:03d}_{a}_vs_{b}"
        write_text(prompt_dir / f"{stem}.md", prompt)
        raw_path = raw_dir / f"{stem}.json"
        key = json.dumps(
            [_cache_path(settings, prompt).stem, settings.dry_run, a, b, items[a], items[b]],
            sort_keys=True,
        )
        digest = hashlib.sha256(key.encode()).hexdigest()
        votes.append({
            "request": digest,
            "raw_file": raw_path.name,
            "pair_index": idx,
            "left_id": a,
            "right_id": b,
        })
        prior = previous.get(digest, {})
        if prior.get("valid") and raw_path.is_file():
            try:
                raw = raw_path.read_text(encoding="utf-8")
                if hashlib.sha256(raw.encode()).hexdigest() == prior.get("response"):
                    responses[idx] = raw
                    continue
            except (OSError, UnicodeError):
                pass
        # Retrying a known invalid vote must bypass its old response cache.
        pending[prior.get("valid") is False].append((idx, prompt))

    reused = len(responses)
    for bypass_cache, batch in pending.items():
        if not batch:
            continue
        dry = [
            json.dumps({
                "winner": "A",
                "analysis": "Dry-run comparison.",
                "reasoning": f"Dry-run selected item {pairs[idx][0]}.",
            })
            for idx, _ in batch
        ]
        results = call_deepseek_many(
            client,
            replace(settings, cache_enabled=False) if bypass_cache else settings,
            [prompt for _, prompt in batch],
            dry,
        )
        for i, (idx, _) in enumerate(batch):
            result = results[i] if i < len(results) else None
            responses[idx] = result if isinstance(result, str) else ""
            write_text(raw_dir / votes[idx]["raw_file"], responses[idx])
    return votes, responses, reused


def _render_ranking(
    items: list[dict[str, str]],
    ranked: list[tuple[int, dict[str, str]]],
    scores: list[float],
    output_prefix: str,
    item_name_key: str,
    audit: dict,
) -> str:
    side_wins = audit["winner_sides"]
    lines = [
        f"# {output_prefix.replace('_', ' ').title()} Pairwise Ranking",
        "",
        (
            f"Valid comparisons: {audit['valid_pairs']}/{audit['planned_pairs']}. Method: {audit['method']}. "
            f"Wins by side: A={side_wins['A']}, B={side_wins['B']}."
        ),
    ]
    if audit["dry_run"]:
        lines.append("Dry run: simulated votes only.")
    if audit["invalid_pairs"]:
        lines.append(f"Excluded {audit['invalid_pairs']} invalid or missing votes.")
    if audit["valid_pairs"] >= MIN_SIDE_WARNING and not all(side_wins.values()):
        lines.append("All valid votes chose the same side; check for possible position bias.")
    if not audit["global_ranking"]:
        reason = (
            "no valid comparisons"
            if not audit["valid_pairs"]
            else f"{audit['components']} disconnected groups"
        )
        lines.append(
            f"No global ranking: {reason}. Items below are in input order, not rank order."
        )
        lines.extend(f"- {i}: {item.get(item_name_key, '')}" for i, item in enumerate(items))
    else:
        lines.extend(["", "| rank | id | score | item |", "|---:|---:|---:|---|"])
        rank = 0
        previous_score = None
        for position, (item_id, item) in enumerate(ranked, start=1):
            score = scores[item_id]
            if score != previous_score:
                rank = position
                previous_score = score
            name = str(item.get(item_name_key, "")).replace("|", r"\|").replace("\n", " ")
            lines.append(f"| {rank} | {item_id} | {score:.6f} | {name} |")
    return "\n".join(lines) + "\n"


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
    seed = settings.seed if settings.seed is not None else 621
    pairs = uniformly_random_pairs(len(items), seed=seed, n_games=n_games)
    ranking_dir = run_dir / "rankings"
    ranking_csv = ranking_dir / f"{output_prefix}_pairwise_results.csv"
    error_csv = ranking_dir / f"{output_prefix}_pairwise_errors.csv"
    audit_path = ranking_dir / f"{output_prefix}_pairwise_audit.json"
    ranking_md = ranking_dir / f"{output_prefix}_ranked.md"
    prompt_dir = run_dir / "prompts" / f"{output_prefix}_pairwise"
    raw_dir = ranking_dir / f"{output_prefix}_pairwise_raw"
    prompt_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    # Rebuild rows from the original response, never from stale winner IDs in a CSV.
    previous = _previous_votes(audit_path, resume_existing)
    votes, responses, reused = _collect_votes(
        pairs,
        items,
        settings,
        client,
        prompt_builder,
        raw_dir,
        prompt_dir,
        previous,
    )
    rows = []
    errors = []
    games = []
    side_wins = {"A": 0, "B": 0}
    left_counts, right_counts = Counter(), Counter()
    for idx, (a, b) in enumerate(pairs):
        left, right = items[a], items[b]
        raw = responses[idx]
        votes[idx]["response"] = hashlib.sha256(raw.encode()).hexdigest()
        base = {"pair_index": idx, "left_id": a, "right_id": b}
        try:
            payload = _parse_vote(raw, left.get(item_name_key, ""), right.get(item_name_key, ""))
        except (ValueError, TypeError) as exc:
            votes[idx]["valid"] = False
            errors.append({**base, "error": str(exc), "raw_response": raw})
            continue
        votes[idx]["valid"] = True
        side = payload["winner"]
        winner, loser = (a, b) if side == "A" else (b, a)
        games.append((winner, loser))
        left_counts[a] += 1
        right_counts[b] += 1
        side_wins[side] += 1
        row = {
            **base,
            "pair_ids": f"{a}|{b}",
            "winner_id": winner,
            "loser_id": loser,
            "Winner": items[winner].get(item_name_key, ""),
            "Loser": items[loser].get(item_name_key, ""),
            "Analysis": str(payload.get("analysis", "")),
            "Reasoning": str(payload.get("reasoning", "")),
            "input_hypo_1": json.dumps(left, ensure_ascii=False),
            "input_hypo_2": json.dumps(right, ensure_ascii=False),
            "raw_response_path": str(raw_dir / votes[idx]["raw_file"]),
        }
        row.update({k.lower(): row[k] for k in ("Winner", "Loser", "Analysis", "Reasoning")})
        rows.append(row)

    with ranking_csv.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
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
            ],
        )
        writer.writeheader()
        writer.writerows(rows)
    if errors or error_csv.exists():
        with error_csv.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle, fieldnames=["pair_index", "left_id", "right_id", "error", "raw_response"]
            )
            writer.writeheader()
            writer.writerows(errors)

    components = _component_count(len(items), games)
    can_rank = bool(games) and components == 1
    scores, method = _score_pairwise_games(len(items), games) if can_rank else ([], "none")
    ranked = sorted(enumerate(items), key=lambda item: -scores[item[0]]) if can_rank else []
    audit = {
        "seed": seed,
        "dry_run": settings.dry_run,
        "method": method,
        "planned_pairs": len(pairs),
        "valid_pairs": len(games),
        "invalid_pairs": len(errors),
        "reused_pairs": reused,
        "components": components,
        "global_ranking": can_rank,
        "winner_sides": side_wins,
        "exposure": [
            {"id": i, "A": left_counts[i], "B": right_counts[i]} for i in range(len(items))
        ],
        "votes": votes,
    }
    write_text(audit_path, json.dumps(audit, indent=2))
    text = _render_ranking(items, ranked, scores, output_prefix, item_name_key, audit)
    write_text(ranking_md, text)
    _write_aliases(run_dir, output_prefix, rows, ranked, scores)
    return text


def _write_aliases(
    run_dir: Path,
    output_prefix: str,
    rows: list[dict[str, object]],
    ranked: list[tuple[int, dict[str, str]]],
    scores: list[float],
) -> None:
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
        for item_id, item in ranked:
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
            writer.writerow({
                "hypothesis": hypothesis_text,
                "answer": answer_text,
                "index": item_id,
                "strength_score": f"{scores[item_id]:.6f}",
            })
