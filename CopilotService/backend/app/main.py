import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status

from app.core.config import settings
from app.db.database import check_db, init_db
from app.routers import events as events_router
from app.routers import incidents as incidents_router
from app.routers import logs as logs_router
from app.routers import metrics as metrics_router
from app.services.detector import IncidentDetector
from app.services.logs_service import LogsService


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize DB, re-queue incomplete RCA tasks, and run detector loop."""
    init_db()
    detector = IncidentDetector()
    logs_service = LogsService()
    app.state.detector = detector
    app.state.logs_service = logs_service
    detector_task: asyncio.Task[None] | None = None
    app.state.detector_task = None

    try:
        await detector.rca.requeue_incomplete()
        if settings.detector_enabled:
            detector_task = asyncio.create_task(
                detector.run_forever(), name="incident-detector"
            )
            app.state.detector_task = detector_task
        yield
    finally:
        logs_service.request_shutdown()
        if detector_task is not None:
            detector_task.cancel()
            await asyncio.gather(detector_task, return_exceptions=True)
        await logs_service.close()
        await detector.close()


app = FastAPI(title=settings.app_name, lifespan=lifespan)

app.include_router(metrics_router.router)
app.include_router(incidents_router.router)
app.include_router(events_router.router)
app.include_router(logs_router.router)


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness and database readiness endpoint."""
    if not check_db():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        )
    return {"status": "ok", "database": "ok"}
