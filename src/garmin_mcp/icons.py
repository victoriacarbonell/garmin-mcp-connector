"""The connector's logo, used in two places:

- As the MCP server icon, which clients may show next to the connector. MCP
  allows `https:` or `data:` icon URIs; `data:` is used so the icon works the
  same locally and deployed, and clients need no extra request to get it.
- As the favicon of the deployed URL, which browsers and Vercel's dashboard pick
  up (see `app.py`).

The image files live in `static/`, inside the package, so they ship with every
install, including the Docker image and Vercel.
"""

from __future__ import annotations

from base64 import b64encode
from pathlib import Path

from mcp.types import Icon

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _data_uri(filename: str, mime_type: str) -> str:
    encoded = b64encode((STATIC_DIR / filename).read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def server_icons() -> list[Icon]:
    """SVG for clients that render it, plus a small PNG for those that do not."""
    return [
        Icon(src=_data_uri("logo.svg", "image/svg+xml"), mime_type="image/svg+xml", sizes=["any"]),
        Icon(src=_data_uri("icon-48.png", "image/png"), mime_type="image/png", sizes=["48x48"]),
    ]
