from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from sourcehaven.api.errors import install_error_handlers
from sourcehaven.api.request_context import HEALTH_URLS, RequestContextMiddleware
from sourcehaven.api.routes import conversations, documents, health, session
from sourcehaven.api.upload_limit import MULTIPART_ALLOWANCE_BYTES, UploadSizeLimitMiddleware
from sourcehaven.composition import ContainerOverrides, build_container
from sourcehaven.config import Settings
from sourcehaven.telemetry.setup import Telemetry


def create_app(
    settings: Settings,
    overrides: ContainerOverrides | None = None,
    *,
    telemetry: Telemetry | None = None,
) -> FastAPI:
    """Build the FastAPI application.

    The container is created by the lifespan, so building the app contacts no service.

    Args:
        settings: Application settings.
        overrides: Collaborators to substitute for the ones built from `settings`.
        telemetry: The process's telemetry. When it is enabled the app is instrumented with its
            providers; `None` means disabled telemetry.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with build_container(settings, overrides, telemetry=telemetry) as container:
            app.state.container = container
            yield

    app: FastAPI = FastAPI(title="Sourcehaven", lifespan=lifespan)
    app.add_middleware(
        UploadSizeLimitMiddleware,
        method="POST",
        path="/api/documents",
        max_body_bytes=settings.max_upload_bytes + MULTIPART_ALLOWANCE_BYTES,
    )
    app.add_middleware(RequestContextMiddleware)
    if telemetry is not None and telemetry.enabled:
        FastAPIInstrumentor.instrument_app(
            app,
            tracer_provider=telemetry.tracer_provider,
            meter_provider=telemetry.meter_provider,
            excluded_urls=HEALTH_URLS,
            exclude_spans=["receive", "send"],
        )
    install_error_handlers(app)
    app.include_router(health.router, prefix="/api/health")
    app.include_router(session.router, prefix="/api/session")
    app.include_router(documents.router, prefix="/api/documents")
    app.include_router(conversations.router, prefix="/api/conversations")
    return app
