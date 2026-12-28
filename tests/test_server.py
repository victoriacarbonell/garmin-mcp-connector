"""Tests for the MCP server as a client sees it over HTTP."""

import asyncio

import httpx2

from garmin_mcp.app import _HTTP_OPTIONS
from garmin_mcp.server import create_mcp_server

PROTOCOL = "2026-07-28"
META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def test_no_change_subscriptions_so_no_stream_is_held_open():
    app = create_mcp_server().streamable_http_app(host="127.0.0.1", **_HTTP_OPTIONS)

    async def post(http, method, params):
        return await http.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, "_meta": META}},
            headers={
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": PROTOCOL,
                "Mcp-Method": method,
            },
        )

    async def scenario():
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http:
                discovered = (await post(http, "server/discover", {})).json()["result"]
                assert not discovered["capabilities"]["tools"].get("listChanged")

                listen = post(http, "subscriptions/listen", {"notifications": {"toolsListChanged": True}})
                # A served subscription never ends, so a regression times out here.
                response = await asyncio.wait_for(listen, timeout=5)
                assert "Method not found" in response.text

    asyncio.run(scenario())
