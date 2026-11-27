import logging
import time
from typing import Final

from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from opentelemetry import trace
from opentelemetry.trace import SpanContext
from starlette.datastructures import MutableHeaders
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

HEALTH_URLS: Final[str] = "/api/health/"
REQUEST_ID_HEADER: Final[str] = "x-request-id"
UNMATCHED_ROUTE: Final[str] = "unmatched"

logger: logging.Logger = logging.getLogger(__name__)


def route_template(scope: Scope) -> str:
    """Return the full path template of the route that serves the request.

    `scope["route"]` is not usable for this: FastAPI nests included routers, so it holds the
    route's path without the router prefix. This resolves the route the same way the
    OpenTelemetry instrumentation does for `http.route`, so logs and spans agree.

    Returns:
        The template such as `/api/conversations/{conversation_id}`, or `"unmatched"` when no
        route matches.
    """
    app: FastAPI = scope["app"]
    template: str | None = None
    for context in iter_route_contexts(app.routes):
        match: Match
        match, _ = context.matches(scope)
        if match == Match.FULL:
            return context.path or UNMATCHED_ROUTE
        if match == Match.PARTIAL and template is None:
            template = context.path
    return template or UNMATCHED_ROUTE


class RequestContextMiddleware:
    """Answer with the trace id as `x-request-id` and log one line per request.

    It must sit inside the OpenTelemetry server span (the instrumentation wraps the whole
    user middleware stack) so the span context is current. Without a valid span context, such
    as when telemetry is disabled, no header is added. Health checks are not logged. Response
    bodies pass through unbuffered, so streaming is unaffected.

    Args:
        app: The wrapped application.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app: ASGIApp = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        if scope["path"].startswith(HEALTH_URLS):
            await self._app(scope, receive, send)
            return

        route: str = route_template(scope)
        span_context: SpanContext = trace.get_current_span().get_span_context()
        status: int | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                if span_context.is_valid:
                    headers: MutableHeaders = MutableHeaders(scope=message)
                    headers[REQUEST_ID_HEADER] = format(span_context.trace_id, "032x")
            await send(message)

        started: float = time.perf_counter()
        try:
            await self._app(scope, receive, send_with_request_id)
        finally:
            logger.info(
                "request",
                extra={
                    "method": scope["method"],
                    "route": route,
                    "status": status if status is not None else 500,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                },
            )
