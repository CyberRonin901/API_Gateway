"""Runbook RAG endpoints — ingestion and listing stored chunks."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status

from app.core.state import get_services
from app.services.rag_service import (
    IngestResult,
    RagConfigurationError,
    RagEmbeddingError,
    StoredDocChunk,
)

router = APIRouter(prefix="/api/rag", tags=["rag"])


@router.get("/runbooks", response_model=list[StoredDocChunk])
async def list_runbooks(request: Request) -> list[StoredDocChunk]:
    """Return all rows stored in ``doc_chunks``."""
    return await get_services(request).rag.list_chunks()


@router.post("/ingest", response_model=IngestResult)
async def ingest_runbooks(request: Request) -> IngestResult:
    """Read Markdown runbooks, embed sections, and refresh ``doc_chunks``."""
    try:
        return await get_services(request).rag.ingest_runbooks()
    except RagConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except RagEmbeddingError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
