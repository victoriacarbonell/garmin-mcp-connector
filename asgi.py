"""Entry point for Vercel (and any other ASGI host).

Vercel imports this module and serves the `app` variable; it never runs
`python -m garmin_mcp`. Configuration comes only from environment variables
(set in the Vercel project), so no `.env` file is read here.

If a required variable is missing, the import fails with a ConfigError that
names it (never its value) and the deployment logs show that message.
"""

import sys
from pathlib import Path

# The package lives in src/. Vercel installs the dependencies from pyproject.toml,
# but does not say whether it installs this project itself, so make the package
# importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from garmin_mcp.app import build_app, configure_logging  # noqa: E402
from garmin_mcp.config import load_settings  # noqa: E402

configure_logging()
app = build_app(load_settings())
