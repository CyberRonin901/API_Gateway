import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.state import AppServices
from app.db.database import check_db, init_db
from app.routers import chat as chat_router
from app.routers import events as events_router
from app.routers import incidents as incidents_router
from app.routers import logs as logs_router
from app.routers import metrics as metrics_router
from app.routers import rag as rag_router
from app.services.chat_service import ChatService
from app.services.detector import IncidentDetector
from app.services.events import EventBus
from app.services.incident_store import IncidentStore
from app.services.logs_service import LogsService
from app.services.loki import LokiClient
from app.services.metrics_service import MetricsService
from app.services.prometheus import PrometheusClient
from app.services.rag_service import RagService
from app.services.rca_service import RCAScheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize DB, wire shared services, re-queue incomplete RCA, and run detector."""
    init_db()
    prom = PrometheusClient()
    loki = LokiClient()
    store = IncidentStore()
    events = EventBus()
    rca = RCAScheduler(store=store)
    metrics = MetricsService(client=prom)
    logs = LogsService(loki=loki)
    detector = IncidentDetector(prom=prom, logs=logs, store=store, events=events, rca=rca)
    rag = RagService()
    chat = ChatService()

    services = AppServices(
        prom=prom,
        loki=loki,
        store=store,
        events=events,
        metrics=metrics,
        logs=logs,
        detector=detector,
        rag=rag,
        chat=chat,
        rca=rca,
    )
    rca.bind_services(services)
    app.state.services = services

    try:
        await rca.requeue_incomplete()
        if settings.detector_enabled:
            services.detector_task = asyncio.create_task(
                detector.run_forever(), name="incident-detector"
            )
        yield
    finally:
        logs.request_shutdown()
        events.close()
        if services.detector_task is not None:
            services.detector_task.cancel()
            await asyncio.gather(services.detector_task, return_exceptions=True)
        await rca.shutdown()
        await prom.close()
        await loki.close()


app = FastAPI(title=settings.app_name, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(metrics_router.router)
app.include_router(incidents_router.router)
app.include_router(events_router.router)
app.include_router(logs_router.router)
app.include_router(rag_router.router)
app.include_router(chat_router.router)


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness and database readiness endpoint."""
    if not check_db():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        )
    return {"status": "ok", "database": "ok"}
