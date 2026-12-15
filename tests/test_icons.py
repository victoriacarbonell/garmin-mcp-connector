"""The logo: favicon routes and the MCP server icon."""

import asyncio
import base64
import json
import re

import httpx2
import pytest

from garmin_mcp.app import build_app
from garmin_mcp.config import AuthSettings, Settings
from garmin_mcp.icons import STATIC_DIR

BASE = "http://localhost:8000"
NO_AUTH = Settings(garmin_api_key="unused")
WITH_AUTH = Settings(
    garmin_api_key="unused",
    auth=AuthSettings(
        public_url=BASE,
        signing_key="k" * 40,
        github_client_id="id",
        github_client_secret="secret",
        github_allowed_user_id=1,
    ),
)


def run(settings, scenario):
    async def main():
        app = build_app(settings)
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url=BASE) as http:
                return await scenario(http)

    return asyncio.run(main())


@pytest.mark.parametrize("settings", [NO_AUTH, WITH_AUTH], ids=["no-auth", "auth"])
@pytest.mark.parametrize(
    "path,filename,media_type",
    [("/favicon.ico", "favicon.ico", "image/x-icon"), ("/favicon.svg", "logo.svg", "image/svg+xml")],
)
def test_favicons_are_public_and_served_from_the_package(settings, path, filename, media_type):
    async def scenario(http):
        response = await http.get(path)  # no token: these are public
        assert response.status_code == 200
        assert response.headers["content-type"].startswith(media_type)
        assert response.headers["content-security-policy"] == "default-src 'none'"
        assert response.content == (STATIC_DIR / filename).read_bytes()

    run(settings, scenario)


def test_logo_svg_has_no_script():
    """Clients are told to be careful with SVG icons because they can run script."""
    svg = (STATIC_DIR / "logo.svg").read_text().lower()
    assert "<script" not in svg
    assert "javascript:" not in svg
    assert not re.search(r"\son\w+\s*=", svg)  # no event handlers such as onload=


def test_server_announces_its_icons_on_initialize():
    async def scenario(http):
        response = await http.post(
            "/mcp",
            json={
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "0"}},
            },  # fmt: skip
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert response.status_code == 200, response.text
        body = response.text
        if response.headers["content-type"].startswith("text/event-stream"):
            body = next(line[5:] for line in body.splitlines() if line.startswith("data:"))
        return json.loads(body)["result"]["serverInfo"]["icons"]

    icons = run(NO_AUTH, scenario)
    by_type = {icon["mimeType"]: icon for icon in icons}
    assert set(by_type) == {"image/svg+xml", "image/png"}
    for mime_type, filename in (("image/svg+xml", "logo.svg"), ("image/png", "icon-48.png")):
        prefix = f"data:{mime_type};base64,"
        assert by_type[mime_type]["src"].startswith(prefix)
        assert base64.b64decode(by_type[mime_type]["src"][len(prefix):]) == (STATIC_DIR / filename).read_bytes()
