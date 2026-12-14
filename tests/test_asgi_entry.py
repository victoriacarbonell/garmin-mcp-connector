"""Tests for asgi.py, the module Vercel imports to serve the app."""

import asyncio
import runpy
from pathlib import Path

import httpx2
import pytest

from garmin_mcp.config import ConfigError

ENTRY = Path(__file__).resolve().parent.parent / "asgi.py"
PUBLIC_URL = "https://garmin-mcp.example.vercel.app"


@pytest.fixture
def env(monkeypatch):
    for name in list(__import__("os").environ):
        if name.startswith(("GARMIN_", "GITHUB_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "dummy")
    monkeypatch.setenv("GARMIN_MCP_PUBLIC_URL", PUBLIC_URL)
    monkeypatch.setenv("GARMIN_MCP_SIGNING_KEY", "k" * 40)
    monkeypatch.setenv("GITHUB_CLIENT_ID", "id")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GITHUB_ALLOWED_USER_ID", "171562677")
    return monkeypatch


def test_entry_serves_the_authorized_app_from_environment_variables(env, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # prove no .env file is needed
    app = runpy.run_path(str(ENTRY))["app"]

    async def scenario():
        # Run the startup/shutdown (lifespan) the MCP session manager needs,
        # as Vercel does when an instance starts.
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url=PUBLIC_URL) as http:
                assert (await http.get("/healthz")).text == "ok"
                unauthenticated = await http.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"Accept": "application/json, text/event-stream"},
                )
                assert unauthenticated.status_code == 401
                resource = (await http.get("/.well-known/oauth-protected-resource/mcp")).json()
                assert resource["resource"] == f"{PUBLIC_URL}/mcp"

    asyncio.run(scenario())


def test_entry_fails_clearly_when_configuration_is_missing(env):
    env.delenv("GARMIN_MCP_SIGNING_KEY")
    with pytest.raises(ConfigError, match="GARMIN_MCP_SIGNING_KEY"):
        runpy.run_path(str(ENTRY))
