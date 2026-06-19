"""Configuration objects for DeepSeek Robin-lite."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-v4-pro"


@dataclass
class DeepSeekSettings:
    """DeepSeek API and retry settings."""

    api_key: str | None = None
    model: str = field(default_factory=lambda: os.getenv("DEEPSEEK_MODEL", DEFAULT_MODEL))
    base_url: str = field(default_factory=lambda: os.getenv("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL))
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout: float = 120.0
    # P2-7: split connect/read/long-read timeouts so synthesis calls do not
    # share the same budget as quick handshake/retry attempts.
    connect_timeout: float = 10.0
    read_timeout: float | None = None
    long_read_timeout: float = 180.0
    write_timeout: float = 30.0
    pool_timeout: float = 10.0
    retries: int = 3
    retry_sleep_seconds: float = 4.0
    dry_run: bool = False
    cache_enabled: bool = True
    cache_dir: str | Path = ".deepseek_robin_lite_cache"
    max_concurrent_requests: int = 4
    seed: int | None = 42
    stream_long_outputs: bool = True
    long_output_token_threshold: int = 3000
    metrics_path: str | Path | None = None


@dataclass
class RobinLiteConfiguration:
    """User-editable scientific discovery configuration."""

    question_goal: str
    supplemental_context: str = ""
    disease_name: str = ""
    candidate_generation_goal: str = ""
    supplemental_file_paths: list[str] = field(default_factory=list)
    evidence_file_paths: list[str] = field(default_factory=list)
    data_file_paths: list[str] = field(default_factory=list)
    output_label: str = "deepseek_robin_lite"
    output_base_dir: str | Path = "robin_output"
    candidate_count: int = 20
    assay_count: int = 8
    literature_query_count: int = 20
    detailed_candidate_count: int = 10
    detailed_assay_count: int = 8
    # P0-3: Robin runs hundreds of pairwise comparisons. Demo notebook overrides
    # this to 8; main package now defaults to 200 to match Robin's resolution.
    ranking_pair_count: int | None = 200
    resume_existing: bool = True
    use_local_evidence: bool = True
    evidence_top_k: int = 8
    evidence_chunk_chars: int = 1800
    validate_dois: bool = True
    doi_validation_timeout: float = 10.0
    crossref_literature_search: bool = True
    crossref_rows_per_query: int = 5
    evidence_context: str = ""
    literature_source_context: str = ""
    literature_review_context: str = ""
    data_analysis_context: str = ""
    closed_loop_update: bool = True
    experimental_result_goal: str = ""
    experimental_feedback_context: str = ""
    language: str = "English"
    project_notes: str = ""

    # P0-2 Round 1: real abstract harvest.
    literature_round1_limit: int = 50
    literature_round2_topk: int = 8
    literature_use_pubmed: bool = True
    literature_use_crossref: bool = True
    literature_use_semantic_scholar: bool = True
    literature_email: str = ""
    literature_cache_dir: str = ".deepseek_robin_lite_cache/literature"
    fulltext_max_chars: int = 60000
    use_fulltext_round2: bool = True

    # P1-4: Falcon-style per-candidate sub-queries.
    # Defaults bumped to match Robin's citation density (≈15-30 refs per report).
    falcon_subqueries: int = 5
    falcon_per_subquery_top_k: int = 4
    falcon_top_candidates: int | None = None
    falcon_top_assays: int | None = None
    # P1-4-B: per-subquery prose narrative review length (target words).
    falcon_per_query_review_words: int = 1000
    # P3-B: section-by-section Falcon report generation to avoid long-context truncation.
    falcon_sectioned_report: bool = True

    # P0-1: closed-loop round 2.
    round_2_enabled: bool = True
    round_2_suffix: str = "_experimental"

    # P1-6: optional embedding rerank.
    use_embedding_rerank: bool = False
    embedding_model_name: str = "sentence-transformers/all-MiniLM-L6-v2"

    # P2-9 / P2-10: prompt caching + resumable stage checkpoints.
    use_prompt_cache: bool = True
    stage_checkpoint_filename: str = "stage_done.json"

    # v2.1.0: Cycle / Round 嵌套。Cycle = 一次有新湿实验数据的迭代；Round = cycle 内 LLM 自我反思（固定 2 轮）。
    current_cycle_index: int = 1
    previous_cycles_context: str = ""

    def validate(self) -> None:
        if not self.question_goal.strip():
            raise ValueError("question_goal is required")
        if self.candidate_count < 1:
            raise ValueError("candidate_count must be at least 1")
        if self.assay_count < 1:
            raise ValueError("assay_count must be at least 1")
        if self.literature_query_count < 1:
            raise ValueError("literature_query_count must be at least 1")
        if self.detailed_candidate_count < 1:
            raise ValueError("detailed_candidate_count must be at least 1")
        if self.detailed_assay_count < 1:
            raise ValueError("detailed_assay_count must be at least 1")
        if self.evidence_top_k < 1:
            raise ValueError("evidence_top_k must be at least 1")
        if self.evidence_chunk_chars < 500:
            raise ValueError("evidence_chunk_chars must be at least 500")
        if self.doi_validation_timeout <= 0:
            raise ValueError("doi_validation_timeout must be positive")
        if self.crossref_rows_per_query < 0:
            raise ValueError("crossref_rows_per_query cannot be negative")
        if self.literature_round1_limit < 1:
            raise ValueError("literature_round1_limit must be at least 1")
        if self.literature_round2_topk < 1:
            raise ValueError("literature_round2_topk must be at least 1")
        if self.falcon_subqueries < 0:
            raise ValueError("falcon_subqueries cannot be negative")
        if self.fulltext_max_chars < 1000:
            raise ValueError("fulltext_max_chars must be at least 1000")
