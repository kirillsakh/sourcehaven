import os
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from sourcehaven.api.app import create_app
from sourcehaven.composition import AppContainer, ContainerOverrides
from sourcehaven.config import Settings
from sourcehaven.telemetry.setup import Telemetry
from tests.support.db import TestDatabaseUrls
from tests.support.telemetry import CapturedTelemetry, capture_telemetry

TEST_TELEMETRY_VARIABLE: str = "SOURCEHAVEN_TEST_TELEMETRY"


DEFAULT_CLIENT_ADDRESS: tuple[str, int] = ("127.0.0.1", 123)


class ApiClient(httpx.AsyncClient):
    """HTTP client that calls the application in-process and exposes its container."""

    def __init__(
        self,
        app: FastAPI,
        container: AppContainer,
        client_address: tuple[str, int] = DEFAULT_CLIENT_ADDRESS,
    ) -> None:
        super().__init__(
            transport=httpx.ASGITransport(app=app, client=client_address),
            base_url="https://testserver",
        )
        self.app: FastAPI = app
        self.container: AppContainer = container


ApiClientFactory = Callable[..., AbstractAsyncContextManager[ApiClient]]


@pytest.fixture
def make_api_client(database_urls: TestDatabaseUrls, tmp_path: Path) -> ApiClientFactory:
    """Return a factory of clients for an app wired to the test database with offline fakes."""

    @asynccontextmanager
    async def build(
        *,
        overrides: ContainerOverrides | None = None,
        settings_overrides: Mapping[str, object] | None = None,
        telemetry: Telemetry | None = None,
        client_address: tuple[str, int] = DEFAULT_CLIENT_ADDRESS,
    ) -> AsyncIterator[ApiClient]:
        """Run an app on the test database and yield a client for it.

        Args:
            overrides: Collaborators to substitute for the ones built from settings.
            settings_overrides: Settings that replace the offline test defaults.
            telemetry: Telemetry for the app; the caller shuts it down. When omitted and
                `SOURCEHAVEN_TEST_TELEMETRY=on`, in-memory telemetry that the client's exit
                shuts down is used, which runs a whole suite with telemetry enabled.
            client_address: The peer address the app sees.
        """
        own_telemetry: CapturedTelemetry | None = None
        if telemetry is None and os.environ.get(TEST_TELEMETRY_VARIABLE) == "on":
            own_telemetry = capture_telemetry()
            telemetry = own_telemetry.telemetry
        values: dict[str, object] = {
            "database_url": database_urls.app,
            "maintenance_database_url": database_urls.maintenance,
            "generation_provider": "fake",
            "embedding_provider": "hash",
            "human_verification": "disabled",
            "cookie_secure": False,
            "uploads_dir": tmp_path / "uploads",
            **(settings_overrides or {}),
        }
        app: FastAPI = create_app(Settings.model_validate(values), overrides, telemetry=telemetry)
        try:
            async with (
                app.router.lifespan_context(app),
                ApiClient(app, app.state.container, client_address) as client,
            ):
                yield client
        finally:
            if own_telemetry is not None:
                own_telemetry.telemetry.shutdown()

    return build


@pytest.fixture
async def api_client(make_api_client: ApiClientFactory) -> AsyncIterator[ApiClient]:
    async with make_api_client() as client:
        yield client
