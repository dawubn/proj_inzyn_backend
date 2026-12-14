from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.db.session import AsyncSessionLocal, engine
from app.services.system_settings import SystemSettingsService

configure_logging()
logger = structlog.get_logger(__name__)


async def sync_ai_models() -> None:
    """Models and the default one follow AZURE_OPENAI_MODELS / AZURE_OPENAI_DEFAULT_MODEL."""
    try:
        async with AsyncSessionLocal() as session:
            system = SystemSettingsService(session)
            await system.sync_ai_models_from_env()
            wanted = settings.AZURE_OPENAI_DEFAULT_MODEL
            if wanted and wanted in settings.ai_models:
                await system.set_model_enabled(wanted, enabled=True)
                await system.set_default_model(wanted)
            await session.commit()
    except Exception:
        # A database without the latest migration must not stop the API.
        logger.exception("AI models could not be synchronized with the configuration")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    logger.info("Starting up", env=settings.APP_ENV)
    await sync_ai_models()
    yield
    await engine.dispose()
    logger.info("Shutting down")


app = FastAPI(
    title="CerberDoc API",
    description="REST API for document completeness analysis using OCR",
    version="0.1.0",
    docs_url="/docs" if settings.APP_DOCS_ENABLED else None,
    redoc_url="/redoc" if settings.APP_DOCS_ENABLED else None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.APP_ALLOWED_HOSTS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Retry-After tells the frontend how long to wait after too many requests;
    # X-Total-Count is the number of all items of a list sent with a limit
    expose_headers=["Content-Disposition", "Retry-After", "X-Total-Count"],
)

register_exception_handlers(app)
app.include_router(api_router, prefix="/api/v1")


@app.get("/health", tags=["health"])  # type: ignore[misc]
async def health_check() -> dict[str, str]:
    return {"status": "ok"}
