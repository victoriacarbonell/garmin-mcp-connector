<h1 align="center">
  <img src="docs/assets/banner.svg" alt="garmin-mcp-connector: my Garmin data, read-only, in Claude and other AI apps" width="100%">
</h1>

<p align="center">
  <a href="https://github.com/victoriacarbonell/garmin-mcp-connector/actions/workflows/tests.yml"><img src="https://github.com/victoriacarbonell/garmin-mcp-connector/actions/workflows/tests.yml/badge.svg" alt="Tests status"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-3776AB" alt="Python 3.12 or newer">
  <img src="https://img.shields.io/badge/deployed%20on-Vercel-000000" alt="Deployed on Vercel">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-PolyForm%20Strict-F472B6" alt="License: PolyForm Strict 1.0.0"></a>
</p>

> ✅ **Ready to use.** It is deployed on Vercel and in use from Claude on the web and on
> mobile.

A personal, read-only [MCP](https://modelcontextprotocol.io) server that lets an AI
assistant read **my own** Garmin data through the official Garmin Connect Personal API.
Single user, no database, no stored history.

It is a standard remote MCP server (Streamable HTTP with MCP-spec authorization), so it
is not tied to one assistant: any compliant client can connect.

Want it for your own Garmin data? See [Run your own instance](#run-your-own-instance).

> **Status.** Every tool is implemented and covered by automated tests, and most have also
> been checked against the real Garmin API. Clients that connect from inside a browser
> are not supported. Details in [What has been tested](#what-has-been-tested).

## Tools

| Tool | Returns |
|---|---|
| `list_activities` | Activities between two dates, paginated, with optional filters (type, subtype, event, text, distance, duration) and sorting |
| `get_activity` | Details of one activity, optionally its workouts |
| `get_activity_laps` | Each lap, strength sets and time in zones, read from the original file; own calculations: pace per lap and heart rate drift |
| `get_training_summary` | Own calculations: totals per period and per week, and comparison with an earlier period |
| `get_fitness_metrics` | VO2 max over a date range, fitness age and heart rate zones |
| `get_daily_health` | One day: daily summary, sleep and HRV |
| `get_health_range` | Daily summaries, sleep, HRV and, on request, water intake over a date range |
| `get_intraday` | One day of heart rate, Body Battery and SpO2; own calculations: values per hour |
| `get_body_composition` | Weight, body composition and weight goals over a date range |
| `get_nutrition` | One day: food logged per meal (needs Garmin Connect+), totals, goals and water |
| `get_health_snapshots` | Health monitoring sessions started on the watch, over a date range |
| `get_menstrual_cycle` | One day: cycle summary (phase, day in cycle, predictions) and day view |

Every response has the same shape:

```json
{ "source": "Garmin Connect Personal API", "garmin_data": {}, "own_calculations": null, "warnings": [] }
```

`garmin_data` holds values exactly as Garmin reports them. `own_calculations` holds
anything this connector computes: `get_training_summary` (where `garmin_data` is `null`),
`get_activity_laps` and `get_intraday` use it. The two are never mixed.

Only endpoints documented in the
[official Swagger](https://developer.garmin.com/gc-developer-program/personal/swagger-docs/)
are used.

Worth knowing from the real API:

- `get_health_range` keeps only the values useful for trends (see `RANGE_FIELDS` in
  `tools.py`): about 1,100 characters per day with all three metrics, down from about
  6,000. `get_daily_health` still returns every field of one day.
- `get_menstrual_cycle` gives the phase as a numeric id (`currentPhase`) whose meaning
  Garmin does not document.
- In a strength session the file repeats the same exercise three times per set and gives it
  as a number. `get_activity_laps` returns it once, with its name from Garmin's FIT SDK.
  Sets only exist if they were recorded one by one on the watch.

## How it is built

```
asgi.py            entry point that Vercel loads (builds the app from env variables)
vercel.json        Vercel settings: functions run in Frankfurt (fra1)
.vercelignore      keeps .env and local files out of Vercel CLI uploads
Dockerfile         container image to run the server anywhere else (see below)
docs/assets/       README banner and the repository's social preview image
src/garmin_mcp/
  config.py        settings from environment variables
  garmin.py        official Garmin client + token renewal, cache, safe errors
  fit.py           decodes the original activity file (laps, sets, zones)
  tools.py         tool logic (plain functions, no MCP)
  server.py        exposes the tools over MCP
  app.py           assembles the web app (MCP endpoint + authorization)
  icons.py         the logo as MCP server icon; static/ holds the image files
  auth/
    provider.py    OAuth logic the MCP SDK calls into
    clients.py     client registration and client metadata documents
    tokens.py      signed, self-contained tokens
    github.py      GitHub login and consent screen
```

Design rules:

- **Nothing is stored.** Instances start and stop on demand (scale to zero), so tokens,
  client registrations and login state are signed tokens, not rows in a database.
- **No health data in logs.** Logs contain tool name, outcome and duration only.
- **No account identifiers in responses.** Names, profile ids and profile image URLs
  are removed before data reaches the assistant.
- **No exact location.** The start and end coordinates of activities and splits are
  removed, because they can reveal a home address. The city name is kept.
- **No free-text notes.** Notes in the menstrual cycle and in health snapshots are never
  returned.
- **Small cache.** In memory, 5 minutes, at most 64 entries.
- **The Garmin key is never in the code or the repository.**

## Authorization

The server is both the OAuth resource server (`/mcp`) and the authorization server.

1. A client calls `/mcp` without a token and gets `401` with a pointer to
   `/.well-known/oauth-protected-resource/mcp`.
2. From there it discovers `/authorize`, `/token` and `/register`.
3. The browser is sent to GitHub. Only the account whose numeric id equals
   `GITHUB_ALLOWED_USER_ID` is accepted.
4. A consent screen shows which application is asking and where access would be sent.
   Nothing is granted until **Allow** is pressed.
5. The client receives an access token (1 hour) and a refresh token (30 days, renewed
   on each use).

Limits worth knowing:

- A single client cannot be revoked. Rotating `GARMIN_MCP_SIGNING_KEY` logs out every
  client at once.
- Security rests on the GitHub account. **Enable two-factor authentication on it.**

## Running locally

Requires Python 3.12+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
cp .env.example .env      # then fill it in
python -m garmin_mcp
```

On Windows (PowerShell):

```powershell
py -3.12 -m venv .venv    # or any installed version from 3.12 up
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest
Copy-Item .env.example .env
python -m garmin_mcp
```

Run `pip install -e ".[dev]"` again whenever `pyproject.toml` changes. On Windows a
missing dependency shows up as `No time zone found with key Europe/Madrid`: Windows has
no time zone database, so it comes from the `tzdata` package.

The endpoint is `http://localhost:8000/mcp`. Test it with
`npx @modelcontextprotocol/inspector` (transport: Streamable HTTP).

To fill in `.env`:

1. **Garmin key**: Garmin Connect Web > Personal API Key > Create Key. It is shown once.
2. **Signing key**: `python -c "import secrets; print(secrets.token_urlsafe(48))"`
3. **GitHub OAuth App**: GitHub > Settings > Developer settings > OAuth Apps > New.
   Callback URL: `http://localhost:8000/auth/github/callback`. Copy the client id and
   generate a client secret.
4. **`GITHUB_ALLOWED_USER_ID`**: the `id` field of `https://api.github.com/users/<username>`.

To try the tools without any login, set `GARMIN_MCP_AUTH_DISABLED=1`. The server then
only accepts `127.0.0.1` and refuses to start on any other host.

### Using it from Claude Code

Claude Code connects from your own machine, so the local server is enough:

```bash
claude mcp add --transport http garmin http://localhost:8000/mcp
```

Then run `/mcp` inside Claude Code, pick `garmin` and authenticate: the browser goes
through the GitHub login and the consent screen. The server must be running whenever
Claude Code uses the tools. Claude on the web and on mobile connect from Anthropic's
servers instead, so they need the deployed, public URL (see below).

## Running with Docker

The `Dockerfile` is not used by Vercel. It packages the same server as a container
image, so it can run on a laptop or on any platform that runs containers, without
depending on Vercel. The image installs only the package and its dependencies, holds
no secrets (they arrive as environment variables at run time) and runs as an
unprivileged user.

Run these from the repository folder, with Docker Desktop open and its engine running
(otherwise `docker` fails with `failed to connect to the docker API`):

```bash
docker build -t garmin-mcp .
docker run --rm -p 8000:8000 --env-file .env garmin-mcp
```

The endpoint is `http://localhost:8000/mcp`, as when running with Python. Notes:

- Inside the container the server listens on `0.0.0.0`, so authorization must be on:
  the server refuses to start with `GARMIN_MCP_AUTH_DISABLED=1`. Use the same `.env` as
  for local runs, with `GARMIN_MCP_PUBLIC_URL=http://localhost:8000` and the GitHub
  OAuth App whose redirect URI is `http://localhost:8000/auth/github/callback`.
- Do not set `GARMIN_MCP_HOST` in that `.env`: the image sets it to `0.0.0.0`, and
  `127.0.0.1` would make the server unreachable from outside the container.
- `--env-file` passes values literally, so do not put quotes around them in `.env`.

Checked on Windows with Docker Desktop: the image builds, and the container starts and
answers `http://localhost:8000/healthz` with `ok`. The GitHub login through the container
has not been tested yet.

## Run your own instance

Each instance serves one person: the GitHub account set in `GITHUB_ALLOWED_USER_ID`,
with that person's Garmin key. To use the connector with your own data, run your own
copy. Do not use someone else's instance, and do not share your Garmin key: it gives
access to your health data.

You need:

- **A Garmin Connect account** and a Personal API key: Garmin Connect Web > Personal API
  Key > Create Key. It is shown only once; keep it like a password.
- **A GitHub account**, the one you will log in with, and its numeric id: the `id`
  field of `https://api.github.com/users/<your-username>`.
- **A Vercel account, created before you start**: go to `vercel.com/signup`, choose the
  free Hobby plan and sign up with **Continue with GitHub**, so that Vercel can see your
  repositories.
- **An MCP client**, for example Claude. Claude's Free plan allows one custom connector.

### 1. Prepare your values

1. Your Garmin Personal API key and your numeric GitHub id, from the list above.
2. A signing key, a long random secret that only your instance knows:
   `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
3. A GitHub OAuth App (GitHub > Settings > Developer settings > OAuth Apps > New). You do
   not know your URL yet, so for now use `https://example.com` as Homepage URL and
   `https://example.com/auth/github/callback` as Redirect URI. Copy the Client ID and
   generate a client secret.

That makes five values: `GARMIN_PERSONAL_API_KEY`, `GARMIN_MCP_SIGNING_KEY`,
`GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` and `GITHUB_ALLOWED_USER_ID`. You do not need
`GARMIN_MCP_PUBLIC_URL`: on Vercel the server finds its own URL.

### 2. Deploy

Deploy your own fork. A fork stays linked to this repository, so you can get updates
with one click.

<p>
  <a href="https://github.com/victoriacarbonell/garmin-mcp-connector/fork"><img src="docs/assets/button-fork.svg" alt="Step 1: Fork on GitHub" width="480"></a>
  <br>
  <a href="https://vercel.com/new"><img src="docs/assets/button-vercel.svg" alt="Step 2: Import into Vercel" width="480"></a>
</p>

1. **Fork on GitHub** opens GitHub's fork page: press **Create fork**. Forks of a public
   repository are public; GitHub's terms allow them.
2. **Import into Vercel** opens a new Vercel project: choose your fork from the list.
   When Vercel asks for access to GitHub, allow only that repository.
3. On the import screen, open **Environment Variables**, add the five values and press
   **Deploy**.

To get updates later, press **Sync fork** on your fork in GitHub; Vercel redeploys on its
own.

### 3. Finish

1. **Point the OAuth App at your URL.** When the deployment finishes, copy your domain
   from the Vercel project's Settings > Domains, e.g. `https://<project>.vercel.app`. In
   the OAuth App, set it as Homepage URL and
   `https://<project>.vercel.app/auth/github/callback` as Redirect URI. No redeploy is
   needed.
2. **Check it.** `https://<project>.vercel.app/healthz` must answer `ok`. If it does not,
   the Vercel project's Logs tab shows the reason; a missing value appears as a
   `ConfigError` naming it.
3. **Connect your client** as in [Connecting a client](#connecting-a-client).

Running your own unmodified copy for a noncommercial purpose is what the license
allows. Modifying it, sharing copies or any commercial use is not; see
[License and disclaimer](#license-and-disclaimer).

## Deploying to Vercel

### Why Vercel

The first plan was Azure Container Apps: a container image in GitHub Container Registry,
the Consumption plan scaled to zero, and a GitHub Actions workflow logging in to Azure
with OIDC. That setup was written but never run. Before the first deployment it was
replaced by Vercel, for these reasons:

- **Cost without surprises.** Azure's monthly free grant is a quota, not a cap: going
  over it is billed, so it needed a budget alert, which only warns. Vercel's Hobby plan
  pauses the project instead of charging.
- **Less to operate.** A push to `main` deploys, with HTTPS included. There is no image
  registry, registry token or Azure identity to maintain.
- **Data location.** Functions can be pinned to Frankfurt (`fra1`) on the free plan,
  which matters for health data.
- **It fit the design.** The server was already stateless and built to scale to zero,
  so it runs as Vercel Functions with no change to its logic: only an entry point
  (`asgi.py`) was added.

The trade-offs are listed under "Limits of running on Vercel" below. Hobby is also for
non-commercial use only, which matches a personal connector. The `Dockerfile` keeps the
server portable if it ever has to move.

### How Vercel runs it

- Vercel's Python runtime imports `asgi.py` (declared in `[tool.vercel]` in
  `pyproject.toml`) and serves its `app` variable, a standard ASGI application.
  `python -m garmin_mcp` is never run there.
- Every request is routed to that app, so `/mcp`, `/authorize`, the `.well-known`
  metadata and `/healthz` all reach it, with no rewrites.
- Each instance runs the app's startup step (lifespan), which the MCP endpoint needs,
  when it starts.
- Configuration comes only from the project's environment variables, set for the
  Production environment only. Preview deployments get no secrets.
- `vercel.json` pins the functions to Frankfurt; every push to `main` deploys to
  production.

### One-time setup

1. In Vercel, import this GitHub repository as a new project. When Vercel asks for
   access to GitHub, allow only this repository. No build settings are needed: Vercel
   reads `[tool.vercel]` in `pyproject.toml`.
2. The first deployment fails because configuration is missing; that is expected. Note
   the production domain under Settings > Domains, e.g. `https://<project>.vercel.app`.
   Do not use the per-deployment URLs with a random suffix: they change every time.
3. Create a GitHub OAuth App for it (GitHub > Settings > Developer settings > OAuth
   Apps). Homepage URL: the production URL. Redirect URI:
   `https://<project>.vercel.app/auth/github/callback`. Leave wildcard matching and the
   device flow off.
4. In the Vercel project, under Settings > Environment Variables, add the variables from
   `.env.example`, **for the Production environment only**, so that preview
   deployments never receive the secrets. `GARMIN_MCP_PUBLIC_URL` is optional on
   Vercel: if unset, the server uses the production domain Vercel provides. If you set
   it, use the production URL with no trailing slash and no path.
5. Redeploy (Deployments > latest > Redeploy). `https://<project>.vercel.app/healthz`
   must answer `ok`. If it does not, the project's Logs tab shows the reason; a missing
   variable appears as a `ConfigError` naming it.

Keep Deployment Protection on its default (previews only). The production URL must
stay public so that clients can reach it; the OAuth flow is what protects it.

### Connecting a client

Give the client the URL `https://<project>.vercel.app/mcp`. It discovers the rest and
opens the GitHub login and the consent screen in a browser. On the consent screen,
check that access goes to the client you expect before pressing **Allow**.

- **Claude on the web:** Settings > Connectors > Add custom connector, with that URL and
  no OAuth credentials or headers.
- **Claude on iPhone:** nothing to set up; the connector added on the web is available
  in the app with the same account.
- **Claude Code:** `claude mcp add --transport http --scope user garmin-vercel <url>`,
  then `/mcp` inside Claude Code to authenticate.

### Limits of running on Vercel

Vercel may run several instances at once, so the 5-minute cache and the single-use
check on authorization codes (which PKCE also covers) apply per instance, and each new
instance asks Garmin for its own token.

## What has been tested

Everything described here is implemented and covered by automated tests that use fakes.
This is what has also been checked with real services, and what has not:

- **Verified locally (November 2026):**
  - The first five tools (`list_activities` without its newer filters, `get_activity`,
    `get_daily_health`, `get_health_range` and `get_menstrual_cycle`) against the real
    Garmin Connect Personal API.
  - The full authorization flow with a real GitHub OAuth App: client registration,
    GitHub login, consent screen, token exchange and MCP calls with the token. Another
    GitHub account is refused before the consent screen, and an invalid token gets
    `401`.
  - Claude Code as a client: login through `/mcp` and real questions answered with
    the right tools.
- **Verified on Vercel (December 2026):** the deployment, the GitHub login and consent
  screen on the public URL, and Claude as a custom connector, on the web and in the
  iPhone app.
  Also, against the real API: sorting by distance and filtering by subtype in
  `list_activities`, activities without coordinates, `get_training_summary`, `get_fitness_metrics`,
  `get_activity_laps` with a run and with strength sessions (sets, repetitions and
  weight), `get_intraday`, and `hydration` in `get_health_range`.
- **Verified only without data in the range:** `get_body_composition`,
  `get_health_snapshots` and `get_nutrition`. Logging food needs Garmin's paid
  Connect+ plan, so a day with food has not been tested. Garmin answered HTTP 500 for an
  account that had never logged any; the tool reports that as "no food log".
- **Not yet verified against the real API:** the other `list_activities` filters.
- **Not yet verified:** ChatGPT and VS Code as clients, and the login flow inside the
  container.
- **Known issue:** `/mcp` sends no CORS headers, so clients that connect from inside a
  browser cannot use it. Clients that connect from a server, such as Claude, are not
  affected.
- **MCP Inspector v2.16 does not connect, but this server is not the cause.** The
  Inspector connects from its own Node process, not from the browser, so CORS does
  not apply. In local tests it stayed on "Connecting..." and never sent a request to
  this server, and it stalled the same way against the official
  `example-server.modelcontextprotocol.io`. Both servers answer `initialize`
  normally from `curl` and from Node. The likely cause is local antivirus software
  that inspects web traffic and holds back the Inspector's event stream; this has
  not been confirmed.

Sections marked _(not yet run)_ contain commands that have not been executed for this
project yet.

## Maintenance

### The Garmin key expires _(not yet run)_

Garmin emails about a week before the key expires (30, 90, 180 days or 1 year, as chosen
when creating it). Symptom if missed: every tool fails with
`Garmin returned HTTP 401 ... The Garmin key may have expired`.

1. Garmin Connect Web > Personal API Key: delete the old key and create a new one.
2. Vercel project > Settings > Environment Variables: edit `GARMIN_PERSONAL_API_KEY`
   (Production) with the new key.
3. Redeploy: Deployments > latest > Redeploy.

Clients stay connected: the Garmin key and the clients' tokens are independent.
Locally, just edit `.env` and restart.
### Logging every client out

Replace `GARMIN_MCP_SIGNING_KEY` in Vercel with a newly generated value and redeploy.
Every client must authorize again. Do this if a device with a connected client is lost.
### Changing the allowed GitHub account

Update `GITHUB_ALLOWED_USER_ID` in Vercel and redeploy. Tokens issued to the previous
account stop working immediately.
### Updating dependencies

```bash
pip install -U -e ".[dev]" && pytest
```

The MCP SDK and the Garmin client are pinned to a major version in `pyproject.toml`.
Read their release notes before raising those bounds; the authorization code relies on
SDK internals described in `app.py`.

The [changelog](CHANGELOG.md) lists what changed in each version. Dependabot watches the
dependencies for known vulnerabilities, and CodeQL scans the code.

### Reading the logs

Vercel project > Logs. Expect lines such as `tool=list_activities outcome=ok ms=412`.
Health data never appears there; if it ever does, treat it as a bug.

### Reporting a security problem

Please report it in private, as the [security policy](SECURITY.md) explains, not in a
public issue.

## Terms of use

The Garmin Connect Personal API is for personal access to your own data, not for
applications serving other users. Read the terms shown when creating the key before
using this with any AI assistant; using a connector sends the returned data to that
assistant's provider.

## License and disclaimer

Copyright © 2026 Victoria Carbonell Sánchez.

This project is **source-available** under the
[PolyForm Strict License 1.0.0](LICENSE). In short (the [license text](LICENSE) is what
counts):

- **You may** read the code and run it, unmodified, for a noncommercial purpose, such as
  your own instance for your own Garmin data.
- **You may not** sell it or use it commercially, share or distribute copies of it, or
  modify it or publish works based on it.

GitHub's terms let anyone view this public repository and fork it on GitHub; the
license grants nothing beyond that. It is not an open-source license. To ask for any
other use, [open an issue](https://github.com/victoriacarbonell/garmin-mcp-connector/issues).

I run it for myself, with my own Garmin key. No hosted instance is offered to anyone
else: to use it, deploy your own with your own key. Garmin's Personal API is meant for
each person to access their own data.

Not affiliated with, endorsed by or sponsored by Garmin. "Garmin" and "Garmin Connect"
are trademarks of Garmin Ltd. or its subsidiaries, used here only to describe what the
software connects to. The logo and banner are original artwork and do not use Garmin's
logos.
