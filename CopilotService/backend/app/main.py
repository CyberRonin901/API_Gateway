from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status

from app.core.config import settings
from app.db.database import check_db, init_db


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Run database schema initialization on application startup."""
    init_db()
    yield

app = FastAPI(title=settings.app_name, lifespan=lifespan)

@app.get("/health")
def health() -> dict[str, str]:
    """Liveness and database readiness endpoint."""
    try:
        check_db()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ok", "database": "ok"}


@app.get("/test")
def test() -> str:
    return "Hello this is the AI Copilot"