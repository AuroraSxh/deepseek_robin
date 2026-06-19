"""Local evidence ingestion and retrieval for DeepSeek Robin-lite (P1-6).

Robin uses Edison/Crow for literature search. This module provides the closest
offline substitute: ingest user-supplied files, chunk them with pysbd
sentence-aware boundaries, retrieve query-relevant snippets via a real BM25
(``rank-bm25``) implementation, and optionally rerank the top hits with a
sentence-transformers embedding model when available.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from deepseek_robin_lite.configuration import RobinLiteConfiguration
from deepseek_robin_lite.utils import write_text


@dataclass
class EvidenceChunk:
    chunk_id: str
    source_path: str
    title: str
    text: str
    score: float = 0.0
    source_tier: str = "local"


class EvidenceStore:
    def __init__(self, chunks: list[EvidenceChunk], *, embedding_model_name: str = "") -> None:
        self.chunks = chunks
        self.embedding_model_name = embedding_model_name
        self._bm25 = None
        self._tokenized_corpus: list[list[str]] | None = None
        self._embedder = None
        self._chunk_embeddings = None
        if chunks:
            self._build_bm25()
            if embedding_model_name:
                self._build_embedder(embedding_model_name)

    def _build_bm25(self) -> None:
        self._tokenized_corpus = [_tokenize(chunk.text + " " + chunk.title) for chunk in self.chunks]
        try:
            from rank_bm25 import BM25Okapi  # type: ignore[import-not-found]

            self._bm25 = BM25Okapi(self._tokenized_corpus)
        except ImportError:
            self._bm25 = None

    def _build_embedder(self, model_name: str) -> None:
        try:
            from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]

            self._embedder = SentenceTransformer(model_name)
            corpus_texts = [chunk.text for chunk in self.chunks]
            self._chunk_embeddings = self._embedder.encode(
                corpus_texts, convert_to_numpy=True, show_progress_bar=False
            )
        except Exception:  # noqa: BLE001 - keep optional dependency soft
            self._embedder = None
            self._chunk_embeddings = None

    def retrieve(self, query: str, top_k: int) -> list[EvidenceChunk]:
        if not query.strip() or not self.chunks:
            return []
        query_tokens = _tokenize(query)
        scores = self._bm25_scores(query_tokens)
        if self._embedder is not None and self._chunk_embeddings is not None:
            scores = self._rerank_with_embeddings(query, scores, top_k=max(top_k * 3, top_k))
        ranked = sorted(enumerate(scores), key=lambda pair: pair[1], reverse=True)
        selected: list[EvidenceChunk] = []
        for chunk_index, score in ranked[:top_k]:
            if score <= 0 and self._bm25 is not None:
                continue
            chunk = self.chunks[chunk_index]
            chunk.score = float(score)
            selected.append(chunk)
        return selected

    def _bm25_scores(self, query_tokens: list[str]) -> list[float]:
        if not query_tokens:
            return [0.0] * len(self.chunks)
        if self._bm25 is not None:
            return [float(score) for score in self._bm25.get_scores(query_tokens)]
        # Fallback: simple bag-of-words IDF-weighted score.
        return _bow_scores(query_tokens, self._tokenized_corpus or [])

    def _rerank_with_embeddings(self, query: str, bm25_scores: list[float], top_k: int) -> list[float]:
        try:
            import numpy as np  # type: ignore[import-not-found]
        except ImportError:
            return bm25_scores
        try:
            query_vec = self._embedder.encode([query], convert_to_numpy=True, show_progress_bar=False)[0]
        except Exception:  # noqa: BLE001
            return bm25_scores
        candidate_indices = sorted(
            range(len(bm25_scores)), key=lambda i: bm25_scores[i], reverse=True
        )[: max(top_k, 1)]
        sims = {}
        for idx in candidate_indices:
            chunk_vec = self._chunk_embeddings[idx]
            denom = float((np.linalg.norm(query_vec) * np.linalg.norm(chunk_vec)) or 1e-9)
            sims[idx] = float(np.dot(query_vec, chunk_vec) / denom)
        # Blend BM25 with cosine similarity (60/40 toward semantic when available).
        blended = list(bm25_scores)
        bm25_max = max(bm25_scores) or 1.0
        sim_max = max(sims.values()) or 1.0
        for idx, sim in sims.items():
            blended[idx] = 0.4 * (bm25_scores[idx] / bm25_max) + 0.6 * (sim / sim_max)
        return blended

    def format_context(self, query: str, top_k: int) -> str:
        retrieved = self.retrieve(query, top_k)
        if not retrieved:
            return "[No local evidence snippets matched this stage.]"
        blocks = []
        for rank, chunk in enumerate(retrieved, start=1):
            blocks.append(
                "\n".join(
                    [
                        f"[Evidence {rank}] (score={chunk.score:.3f}, tier={chunk.source_tier})",
                        f"Source: {chunk.source_path}",
                        f"Chunk: {chunk.chunk_id}",
                        chunk.text.strip(),
                    ]
                )
            )
        return "\n\n".join(blocks)

    def structured_context(self, query: str, top_k: int) -> list[dict[str, str | float]]:
        """Return structured citations usable by downstream consumers."""

        retrieved = self.retrieve(query, top_k)
        records: list[dict[str, str | float]] = []
        for rank, chunk in enumerate(retrieved, start=1):
            records.append(
                {
                    "rank": rank,
                    "snippet_id": chunk.chunk_id,
                    "source_path": chunk.source_path,
                    "source_tier": chunk.source_tier,
                    "score": round(float(chunk.score), 4),
                    "preview": chunk.text.strip()[:300],
                }
            )
        return records

    def save(self, run_dir: Path) -> None:
        evidence_dir = run_dir / "evidence"
        evidence_dir.mkdir(exist_ok=True)
        payload = [asdict(chunk) for chunk in self.chunks]
        write_text(evidence_dir / "evidence_index.json", json.dumps(payload, indent=2))
        with (evidence_dir / "evidence_index.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["chunk_id", "source_path", "title", "source_tier", "text_preview"])
            for chunk in self.chunks:
                writer.writerow(
                    [
                        chunk.chunk_id,
                        chunk.source_path,
                        chunk.title,
                        chunk.source_tier,
                        chunk.text[:240].replace("\n", " "),
                    ]
                )


def build_evidence_store(config: RobinLiteConfiguration, run_dir: Path) -> EvidenceStore:
    paths = list(dict.fromkeys([*config.evidence_file_paths, *config.supplemental_file_paths]))
    chunks: list[EvidenceChunk] = []

    if config.supplemental_context.strip():
        chunks.extend(
            _chunk_text(
                text=config.supplemental_context,
                source_path="[supplemental_context]",
                title="supplemental context",
                chunk_chars=config.evidence_chunk_chars,
            )
        )

    if config.data_analysis_context.strip():
        chunks.extend(
            _chunk_text(
                text=config.data_analysis_context,
                source_path="[data_analysis_context]",
                title="data analysis context",
                chunk_chars=config.evidence_chunk_chars,
            )
        )

    for raw_path in paths:
        if not raw_path or not raw_path.strip():
            continue
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            raise ValueError(f"Evidence file path must be absolute: {raw_path}")
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Evidence file does not exist: {path}")
        text = _read_evidence_file(path)
        chunks.extend(
            _chunk_text(
                text=text,
                source_path=str(path),
                title=path.name,
                chunk_chars=config.evidence_chunk_chars,
            )
        )

    embedding_model_name = (
        config.embedding_model_name
        if getattr(config, "use_embedding_rerank", False)
        else ""
    )
    store = EvidenceStore(chunks, embedding_model_name=embedding_model_name)
    store.save(run_dir)
    write_text(
        run_dir / "evidence" / "README.md",
        "\n".join(
            [
                "# Local Evidence Store",
                "",
                "Chunks are produced by sentence-aware (pysbd) splitting and ranked with",
                "BM25 (`rank-bm25`). When `use_embedding_rerank=True` is set in the run",
                "configuration, the top BM25 candidates are reranked using",
                f"`{config.embedding_model_name}` if installed.",
            ]
        ),
    )
    return store


def _read_evidence_file(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _read_pdf(path)
    if suffix == ".csv":
        return _read_csv(path)
    return path.read_text(encoding="utf-8", errors="replace")


def _read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "PDF evidence requires pypdf. Install it or convert the PDF to text/markdown."
        ) from exc
    reader = PdfReader(str(path))
    pages = []
    for index, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        pages.append(f"\n\n[PDF page {index}]\n{text}")
    return "".join(pages)


def _read_csv(path: Path) -> str:
    rows: list[str] = []
    with path.open(encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle)
        for index, row in enumerate(reader, start=1):
            values = "; ".join(f"{key}: {value}" for key, value in row.items())
            rows.append(f"row {index}: {values}")
    return "\n".join(rows)


def _sentence_split(text: str) -> list[str]:
    try:
        import pysbd  # type: ignore[import-not-found]

        segmenter = pysbd.Segmenter(language="en", clean=False)
        return [sentence.strip() for sentence in segmenter.segment(text) if sentence.strip()]
    except ImportError:
        # Fallback: naive sentence split on punctuation + line breaks.
        return [piece.strip() for piece in re.split(r"(?<=[.!?])\s+|\n{2,}", text) if piece.strip()]


def _chunk_text(text: str, source_path: str, title: str, chunk_chars: int) -> list[EvidenceChunk]:
    normalized = re.sub(r"[ \t]+", " ", text).strip()
    if not normalized:
        return []
    sentences = _sentence_split(normalized)
    if not sentences:
        return []
    chunks: list[EvidenceChunk] = []
    buffer: list[str] = []
    buffer_len = 0
    index = 1
    overlap_chars = min(250, chunk_chars // 5)

    def flush() -> None:
        nonlocal buffer, buffer_len, index
        if not buffer:
            return
        chunk_text = " ".join(buffer).strip()
        if chunk_text:
            chunks.append(
                EvidenceChunk(
                    chunk_id=f"{Path(source_path).name or 'context'}::{index}",
                    source_path=source_path,
                    title=title,
                    text=chunk_text,
                )
            )
            index += 1
        # Build overlap from tail of buffer.
        overlap_text = ""
        for sentence in reversed(buffer):
            if len(overlap_text) + len(sentence) + 1 > overlap_chars:
                break
            overlap_text = sentence + " " + overlap_text
        buffer = [overlap_text.strip()] if overlap_text.strip() else []
        buffer_len = len(buffer[0]) if buffer else 0

    for sentence in sentences:
        addition = len(sentence) + (1 if buffer else 0)
        if buffer_len + addition > chunk_chars and buffer:
            flush()
            addition = len(sentence) + (1 if buffer else 0)
        buffer.append(sentence)
        buffer_len += addition
    flush()
    return chunks


def _tokenize(text: str) -> list[str]:
    return [token.lower() for token in re.findall(r"[A-Za-z0-9_]{2,}", text)]


def _bow_scores(query_tokens: list[str], corpus_tokens: list[list[str]]) -> list[float]:
    if not corpus_tokens:
        return []
    doc_count = len(corpus_tokens)
    document_frequency: dict[str, int] = {}
    for tokens in corpus_tokens:
        for token in set(tokens):
            document_frequency[token] = document_frequency.get(token, 0) + 1
    scores: list[float] = []
    for tokens in corpus_tokens:
        if not tokens:
            scores.append(0.0)
            continue
        counts: dict[str, int] = {}
        for token in tokens:
            counts[token] = counts.get(token, 0) + 1
        score = 0.0
        chunk_len = max(len(tokens), 1)
        for token in query_tokens:
            tf = counts.get(token, 0)
            if not tf:
                continue
            idf = (doc_count + 1) / (document_frequency.get(token, 0) + 1)
            score += (tf / chunk_len) * idf
        scores.append(score)
    return scores
