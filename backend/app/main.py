"""FastAPI application entrypoint for CodePath AI (Phase 1)."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import api_router
from app.core.config import get_settings
from app.core.exceptions import CodePathError
from app.core.logging import configure_logging, get_logger

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize logging and verify storage directory on application startup."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    storage_dir = settings.get_storage_dir()
    logger.info(
        "Starting %s v%s (storage_ready=%s)",
        settings.APP_NAME,
        settings.APP_VERSION,
        storage_dir.exists(),
    )
    yield
    logger.info("Shutting down %s", settings.APP_NAME)


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)

    application = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description=(
            "Dependency-Aware Intelligent System for Codebase Understanding "
            "and Developer Onboarding — Phase 1: Repository Ingestion & Inventory."
        ),
        lifespan=lifespan,
    )

    @application.exception_handler(CodePathError)
    async def codepath_error_handler(_request: Request, exc: CodePathError) -> JSONResponse:
        logger.warning("Handled error [%s]: %s", exc.error_code, exc.message)
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.error_code, "message": exc.message}},
        )

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        first_err = exc.errors()[0] if exc.errors() else None
        msg = "Invalid request payload."
        if first_err:
            loc = ".".join(str(part) for part in first_err.get("loc", []) if part != "body")
            detail = first_err.get("msg", "Invalid value")
            msg = f"{loc}: {detail}" if loc else str(detail)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"error": {"code": "validation_error", "message": msg}},
        )

    @application.exception_handler(Exception)
    async def unexpected_error_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled server error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "code": "internal_server_error",
                    "message": "An unexpected internal server error occurred.",
                }
            },
        )

    allow_origins = [
        origin.strip()
        for origin in settings.CORS_ALLOW_ORIGINS.split(",")
        if origin.strip()
    ]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_origin_regex=settings.CORS_ALLOW_ORIGIN_REGEX or None,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(api_router)
    return application


app = create_app()
