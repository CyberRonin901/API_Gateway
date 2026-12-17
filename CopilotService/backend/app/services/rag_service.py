"""Runbook ingestion and pgvector similarity search for RAG."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector_async
from psycopg.rows import dict_row
from pydantic import BaseModel
from pydantic_ai.embeddings import Embedder, EmbeddingSettings
from pydantic_ai.embeddings.google import GoogleEmbeddingModel
from pydantic_ai.providers.google import GoogleProvider

from app.core.config import settings

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class RagConfigurationError(RuntimeError):
    """Raised when required RAG embedding configuration is missing."""


class RagEmbeddingError(RuntimeError):
    """Raised when the embedding provider fails or returns invalid vectors."""


class DocChunk(BaseModel):
    """Single Markdown section prepared for embedding and storage."""

    source: str
    heading: str
    content: str


class IngestResult(BaseModel):
    """Summary returned after ingesting runbook Markdown files."""

    files_processed: int
    chunks_stored: int
    sources: list[str]


class RunbookSearchResult(BaseModel):
    """Single runbook chunk returned by similarity search."""

    source: str
    heading: str
    content: str
    score: float


class StoredDocChunk(BaseModel):
    """Stored runbook chunk row from ``doc_chunks`` (excluding raw embedding)."""

    id: int
    source: str
    heading: str
    content: str


def chunk_markdown(source: str, text: str) -> list[DocChunk]:
    """Split a Markdown document by ``##`` headings, preserving ``# Title`` context."""
    chunks: list[DocChunk] = []
    title: str | None = None
    current_heading: str | None = None
    current_lines: list[str] = []
    in_fence = False

    def _flush() -> None:
        body = "\n".join(current_lines).strip()
        if current_heading is None:
            if not body:
                return
            content = f"# {title}\n\n{body}" if title else body
            chunks.append(DocChunk(source=source, heading="", content=content))
            return

        parts: list[str] = []
        if title:
            parts.append(f"# {title}")
        parts.append(f"## {current_heading}")
        if body:
            parts.append(body)
        chunks.append(DocChunk(source=source, heading=current_heading, content="\n\n".join(parts)))

    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            current_lines.append(line)
            continue

        if not in_fence:
            if title is None and current_heading is None and line.startswith("# "):
                title = line[2:].strip()
                continue
            if line.startswith("## "):
                _flush()
                current_heading = line[3:].strip()
                current_lines = []
                continue

        current_lines.append(line)

    _flush()
    return chunks


class RagService:
    """Ingests runbook Markdown files and searches ``doc_chunks`` in pgvector."""

    def __init__(
        self,
        database_url: str | None = None,
        runbooks_dir: str | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        self._database_url = database_url or settings.database_url
        raw_dir = Path(runbooks_dir or settings.runbooks_dir)
        self._runbooks_dir = raw_dir if raw_dir.is_absolute() else _PROJECT_ROOT / raw_dir
        self._embedder = embedder

    def _get_embedder(self) -> Embedder:
        if self._embedder is None:
            api_key = settings.resolved_embedding_api_key
            if not api_key:
                raise RagConfigurationError(
                    "Missing embedding API key. Set EMBEDDING_API_KEY or LLM_API_KEY."
                )
            provider = GoogleProvider(api_key=api_key)
            model = GoogleEmbeddingModel(settings.embedding_model, provider=provider)
            self._embedder = Embedder(
                model,
                settings=EmbeddingSettings(dimensions=settings.embedding_dim),
            )
        return self._embedder

    async def _connect(self) -> psycopg.AsyncConnection[dict[str, Any]]:
        conn = await psycopg.AsyncConnection.connect(
            self._database_url,
            connect_timeout=5,
            row_factory=dict_row,
        )
        try:
            await register_vector_async(conn)
        except Exception:
            await conn.close()
            raise
        return conn

    def load_runbook_chunks(self) -> tuple[list[str], list[DocChunk]]:
        """Read all Markdown runbooks in ``runbooks_dir`` and split them into chunks."""
        if not self._runbooks_dir.is_dir():
            raise FileNotFoundError(f"Runbooks directory not found: {self._runbooks_dir}")

        files = sorted(self._runbooks_dir.glob("*.md"))
        if not files:
            raise FileNotFoundError(f"No Markdown runbooks found in: {self._runbooks_dir}")

        sources: list[str] = []
        chunks: list[DocChunk] = []
        for path in files:
            sources.append(path.name)
            text = path.read_text(encoding="utf-8")
            chunks.extend(chunk_markdown(path.name, text))

        return sources, chunks

    async def ingest_runbooks(self) -> IngestResult:
        """Embed all runbook chunks and refresh ``doc_chunks`` in one transaction."""
        sources, chunks = self.load_runbook_chunks()
        embedder = self._get_embedder()

        try:
            embed_result = await embedder.embed_documents([chunk.content for chunk in chunks])
        except Exception as exc:
            raise RagEmbeddingError(f"Failed to generate embeddings: {exc}") from exc

        embeddings = embed_result.embeddings
        if len(embeddings) != len(chunks):
            raise RagEmbeddingError(
                f"Expected {len(chunks)} embeddings, got {len(embeddings)}."
            )

        expected_dim = settings.embedding_dim
        rows: list[tuple[str, str, str, Vector]] = []
        for chunk, vec in zip(chunks, embeddings, strict=True):
            if len(vec) != expected_dim:
                raise RagEmbeddingError(
                    f"Expected embedding dimension {expected_dim}, got {len(vec)}."
                )
            rows.append((chunk.source, chunk.heading, chunk.content, Vector(vec)))

        async with await self._connect() as conn, conn.transaction():
            await conn.execute("DELETE FROM doc_chunks")
            async with conn.cursor() as cur:
                await cur.executemany(
                    """
                    INSERT INTO doc_chunks (source, heading, content, embedding)
                    VALUES (%s, %s, %s, %s)
                    """,
                    rows,
                )

        return IngestResult(
            files_processed=len(sources),
            chunks_stored=len(chunks),
            sources=sources,
        )

    async def list_chunks(self) -> list[StoredDocChunk]:
        """Return all stored runbook chunks ordered by source and ID."""
        async with await self._connect() as conn:
            cur = await conn.execute(
                """
                SELECT id, source, heading, content
                FROM doc_chunks
                ORDER BY source, id
                """
            )
            rows = await cur.fetchall()

        return [StoredDocChunk.model_validate(row) for row in rows]

    async def search_runbooks(
        self, query: str, top_k: int | None = None
    ) -> list[RunbookSearchResult]:
        """Embed a query and return the top matching runbook chunks by cosine similarity."""
        cleaned = query.strip()
        if not cleaned:
            raise ValueError("Query must not be empty")

        limit = top_k if top_k is not None else settings.rag_default_top_k
        if limit < 1:
            raise ValueError("top_k must be >= 1")

        embedder = self._get_embedder()
        try:
            embed_result = await embedder.embed_query(cleaned)
        except Exception as exc:
            raise RagEmbeddingError(f"Failed to embed query: {exc}") from exc

        if len(embed_result.embeddings) != 1:
            raise RagEmbeddingError(
                f"Expected 1 query embedding, got {len(embed_result.embeddings)}."
            )
        vec = embed_result.embeddings[0]
        if len(vec) != settings.embedding_dim:
            raise RagEmbeddingError(
                f"Expected embedding dimension {settings.embedding_dim}, got {len(vec)}."
            )

        query_vector = Vector(vec)
        async with await self._connect() as conn:
            cur = await conn.execute(
                """
                SELECT source, heading, content, 1 - (embedding <=> %s) AS score
                FROM doc_chunks
                ORDER BY embedding <=> %s
                LIMIT %s
                """,
                (query_vector, query_vector, limit),
            )
            rows = await cur.fetchall()

        return [
            RunbookSearchResult(
                source=row["source"],
                heading=row["heading"],
                content=row["content"],
                score=round(float(row["score"]), 4),
            )
            for row in rows
        ]


async def search_runbooks(query: str, top_k: int = 3) -> list[RunbookSearchResult]:
    """Embed ``query`` and return the top matching runbook chunks from ``doc_chunks``."""
    return await RagService().search_runbooks(query, top_k=top_k)
