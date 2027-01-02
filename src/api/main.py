"""Main FastAPI application."""
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg.errors import QueryCanceled
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware

from src.api.database import get_api_db
from src.api.docs import router as docs_router
from src.api.routers import entities, news, predictions
from src.config.settings import VERSION, settings
from src.models.entities import Entity
from src.utils.redact import redact_url
from src.utils.script_logging import configure_script_logging

# Configure logging
configure_script_logging(settings.log_level)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    # Attach DB log handler once the app (and therefore DB pool) is ready
    handler = None
    if not settings.api_postgres_user:
        try:
            from src.utils.db_log_handler import attach_db_handler
            handler = attach_db_handler(source="api")
        except Exception as e:
            # Only the type: the message of a connection error can carry the DB URL.
            logger.warning("DB log handler not attached (%s)", type(e).__name__)

    logger.info("Starting ANPS-TradeMeUp API...")
    logger.info(f"Environment: {settings.app_env}")
    logger.info(f"Database: {redact_url(settings.database_url)}")
    logger.info(f"LLM Provider: {settings.llm_provider}")
    try:
        yield
    finally:
        logger.info("Shutting down ANPS-TradeMeUp API...")
        if handler is not None:
            logging.getLogger().removeHandler(handler)
            handler.close()


# Create FastAPI application
app = FastAPI(
    title="ANPS-TradeMeUp API",
    description="ANPS (AI News Prediction System) - Multi-Agent News-Based Market Prediction System",
    version=VERSION,
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan
)

# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.api_trusted_hosts)


@app.middleware("http")
async def set_security_headers(request: Request, call_next):
    try:
        response = await call_next(request)
    except DBAPIError as error:
        if not isinstance(error.orig, QueryCanceled):
            raise
        response = JSONResponse({"detail": "The database query was canceled. Try again later."}, status_code=503)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "environment": settings.app_env,
        "version": VERSION,
        "llm_provider": settings.llm_provider
    }


@app.get("/ready", include_in_schema=False)
def readiness_check(db: Session = Depends(get_api_db)):
    """Verify that the API login can use the database tables."""
    try:
        db.execute(select(Entity.entity_id).limit(0))
    except SQLAlchemyError:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}


@app.get("/")
async def root():
    """Root endpoint."""
    return {
        "message": "ANPS-TradeMeUp API",
        "version": VERSION,
        "docs": "/docs",
        "health": "/health"
    }


# Include routers
app.include_router(docs_router)
app.include_router(predictions.router, prefix=settings.api_v1_prefix)
app.include_router(news.router, prefix=settings.api_v1_prefix)
app.include_router(entities.router, prefix=settings.api_v1_prefix)
