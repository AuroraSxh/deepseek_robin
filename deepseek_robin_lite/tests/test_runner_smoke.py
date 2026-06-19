"""End-to-end smoke test using a fake DeepSeek client.

We replace ``call_deepseek`` and ``call_deepseek_many`` with deterministic
fakes so we can exercise the pipeline without hitting the network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import deepseek_robin_lite.runner as runner_module
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration


def _fake_call(client, settings, prompt, dry_run_response=None, **kwargs):
    return dry_run_response or "[fake DeepSeek output]\n\n" + prompt[:200]


def _fake_call_many(client, settings, prompts, dry_run_responses=None, **kwargs):
    dry_run_responses = dry_run_responses or [None] * len(prompts)
    return [
        d or "[fake DeepSeek output]\n\n" + prompt[:200]
        for prompt, d in zip(prompts, dry_run_responses, strict=True)
    ]


@pytest.fixture
def fake_deepseek(monkeypatch):
    # Patch every site that imports call_deepseek / call_deepseek_many.
    import deepseek_robin_lite.analyses as analyses
    import deepseek_robin_lite.assays as assays
    import deepseek_robin_lite.candidates as candidates
    import deepseek_robin_lite.closed_loop as closed_loop
    import deepseek_robin_lite.falcon as falcon
    import deepseek_robin_lite.literature as literature
    import deepseek_robin_lite.ranking as ranking

    for module in (analyses, assays, candidates, closed_loop, falcon, literature, ranking, runner_module):
        if hasattr(module, "call_deepseek"):
            monkeypatch.setattr(module, "call_deepseek", _fake_call)
        if hasattr(module, "call_deepseek_many"):
            monkeypatch.setattr(module, "call_deepseek_many", _fake_call_many)

    # Avoid real network calls inside literature_sources.
    import deepseek_robin_lite.literature_sources as ls

    monkeypatch.setattr(ls, "_safe_get", lambda *a, **k: None)


def test_run_pipeline_in_dry_run(tmp_path, fake_deepseek, monkeypatch):
    monkeypatch.chdir(tmp_path)
    output_dir = tmp_path / "out"
    config = RobinLiteConfiguration(
        question_goal="Investigate mitophagy in dry AMD",
        disease_name="dry age-related macular degeneration",
        candidate_generation_goal="find druggable mitophagy regulators",
        candidate_count=3,
        assay_count=2,
        literature_query_count=2,
        detailed_candidate_count=2,
        detailed_assay_count=1,
        ranking_pair_count=3,
        falcon_subqueries=1,
        round_2_enabled=True,
        use_fulltext_round2=False,
        validate_dois=False,
        output_base_dir=str(output_dir),
    )
    settings = DeepSeekSettings(dry_run=True, max_concurrent_requests=1, cache_enabled=False)
    run_dir = runner_module.run_robin_lite(config, settings)
    assert run_dir.exists()
    assert (run_dir / "ROBIN_LITE_FULL_REPORT.md").exists()
    assert (run_dir / "stage_done.json").exists()
    assert (run_dir / "run_provenance.json").exists()
    state = json.loads((run_dir / "stage_done.json").read_text(encoding="utf-8"))
    assert "integrated_report" in state
