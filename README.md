# Garmin MCP connector

> 🚧 **Work in progress.** This project is not finished yet: it works locally with real
> data, a real GitHub login and Claude Code, but it has not been deployed yet.

A personal, read-only [MCP](https://modelcontextprotocol.io) server that lets an AI
assistant read **my own** Garmin data through the official Garmin Connect Personal API.
Single user, no database, no stored history.

It is a standard remote MCP server (Streamable HTTP with MCP-spec authorization), so it
is not tied to one assistant: any compliant client can connect.

> **Current status.** Phases 1 and 2 are implemented and covered by automated tests that
> use fakes.
>
> - **Verified locally (November 2026):**
>   - All five tools against the real Garmin Connect Personal API.
>   - The full authorization flow with a real GitHub OAuth App: client registration,
>     GitHub login, consent screen, token exchange and MCP calls with the token. Another
>     GitHub account is refused before the consent screen, and an invalid token gets
>     `401`.
>   - Claude Code as a client: login through `/mcp` and real questions answered with
>     the right tools.
> - **Not yet verified:** the Azure deployment, and Claude on the web or mobile (they
>   need the deployed, public URL).
> - **Known issue:** `/mcp` sends no CORS headers, so clients that connect from inside a
>   browser cannot use it. Clients that connect from a server, such as Claude, are not
>   affected.
> - **MCP Inspector v2.16 does not connect, but this server is not the cause.** The
>   Inspector connects from its own Node process, not from the browser, so CORS does
>   not apply. In local tests it stayed on "Connecting..." and never sent a request to
>   this server, and it stalled the same way against the official
>   `example-server.modelcontextprotocol.io`. Both servers answer `initialize`
>   normally from `curl` and from Node. The likely cause is local antivirus software
>   that inspects web traffic and holds back the Inspector's event stream; this has
>   not been confirmed.
>
> Sections marked _(not yet run)_ contain commands that have not been executed for this
> project yet.

## Tools

| Tool | Returns |
|---|---|
| `list_activities` | Activities between two dates, optional type filter, paginated |
| `get_activity` | Details of one activity, optionally its workouts |
| `get_daily_health` | One day: daily summary, sleep and HRV |
| `get_health_range` | Daily summaries, sleep and HRV over a date range |
| `get_menstrual_cycle` | One day: cycle summary (phase, day in cycle, predictions) and day view |

Every response has the same shape:

```json
{ "source": "Garmin Connect Personal API", "garmin_data": {}, "own_calculations": null, "warnings": [] }
```

`garmin_data` holds values exactly as Garmin reports them. `own_calculations` is for
anything this connector computes; it is `null` today. The two are never mixed.

Only endpoints documented in the
[official Swagger](https://developer.garmin.com/gc-developer-program/personal/swagger-docs/)
are used.

Worth knowing from the real API:

- `get_health_range` keeps only the values useful for trends (see `RANGE_FIELDS` in
  `tools.py`): about 1,100 characters per day with all three metrics, down from about
  6,000. `get_daily_health` still returns every field of one day.
- `get_menstrual_cycle` gives the phase as a numeric id (`currentPhase`) whose meaning
  Garmin does not document.

## How it is built

```
src/garmin_mcp/
  config.py        settings from environment variables
  garmin.py        official Garmin client + token renewal, cache, safe errors
  tools.py         tool logic (plain functions, no MCP)
  server.py        exposes the tools over MCP
  app.py           assembles the web app (MCP endpoint + authorization)
  auth/
    provider.py    OAuth logic the MCP SDK calls into
    clients.py     client registration and client metadata documents
    tokens.py      signed, self-contained tokens
    github.py      GitHub login and consent screen
```

Design rules:

- **Nothing is stored.** The container scales to zero, so tokens, client registrations
  and login state are signed tokens, not rows in a database.
- **No health data in logs.** Logs contain tool name, outcome and duration only.
- **No account identifiers in responses.** Names, profile ids and profile image URLs
  are removed before data reaches the assistant.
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

## Trying it on Vercel _(not yet run)_

A lighter alternative to Azure, being evaluated. On the free Hobby plan Vercel
pauses a project that exceeds its limits instead of charging, so no budget alert is
needed. `asgi.py` is the entry point, `vercel.json` pins the functions to Frankfurt
(`fra1`) and `.vercelignore` keeps `.env` out of CLI uploads.

1. In Vercel, import this GitHub repository as a new project. No build settings are
   needed: Vercel reads `[tool.vercel]` in `pyproject.toml`.
2. The first deployment fails because configuration is missing; that is expected. Note
   the production URL, e.g. `https://<project>.vercel.app`.
3. Create a GitHub OAuth App for it, with callback
   `https://<project>.vercel.app/auth/github/callback`.
4. In the project, under Settings > Environment Variables, add the variables from
   `.env.example`, **for the Production environment only**, so that preview
   deployments never receive the secrets. Set `GARMIN_MCP_PUBLIC_URL` to the
   production URL, with no trailing slash and no path.
5. Redeploy. Check `https://<project>.vercel.app/healthz` (expects `ok`) and the
   runtime logs for `starting` or configuration errors.
6. Connect a client to `https://<project>.vercel.app/mcp`.

For a first test a dummy `GARMIN_PERSONAL_API_KEY` is enough: login, consent and the
tool list work, and tool calls fail cleanly with a Garmin 401. Put the real key in
only once the rest works.

Keep Deployment Protection on its default (previews only). The production URL must
stay public so that clients can reach it; the OAuth flow is what protects it.

Known differences from Azure: Vercel may run several instances at once, so the
5-minute cache and the single-use check on authorization codes (which PKCE also
covers) apply per instance, and each new instance asks Garmin for its own token.

## Deploying to Azure _(not yet run)_

Target: Azure Container Apps, Consumption plan, scale to zero, at most one replica.
Image in GitHub Container Registry, deployed by the manual **Deploy** workflow.

Cost: the Consumption plan includes a monthly free grant per subscription (180,000
vCPU-seconds, 360,000 GiB-seconds and 2 million requests, per Microsoft's pricing page
at the time of writing). A connector used by one person and scaled to zero is expected
to stay inside it. That is a quota, not a spending cap, hence the budget alert below.

### One-time setup

Requires an Azure subscription and the
[Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli). The commands below
are for bash (Git Bash on Windows).

```bash
az login
az extension add --name containerapp --upgrade
az provider register --namespace Microsoft.App
az provider register --namespace Microsoft.OperationalInsights   # Log Analytics
```

Then create the resource group and the environment. The environment also creates a Log
Analytics workspace, which keeps the logs for 30 days (they hold no health data, see
"Reading the logs").

```bash
RG=rg-garmin-mcp
ENVIRONMENT=cae-garmin-mcp
APP=garmin-mcp
LOCATION=westeurope

az group create --name $RG --location $LOCATION
az containerapp env create --name $ENVIRONMENT --resource-group $RG --location $LOCATION

# The public URL is known before the app exists: <app>.<environment default domain>
DOMAIN=$(az containerapp env show --name $ENVIRONMENT --resource-group $RG --query properties.defaultDomain -o tsv)
PUBLIC_URL="https://$APP.$DOMAIN"
echo $PUBLIC_URL
```

Create a **second** GitHub OAuth App for production, with callback
`<PUBLIC_URL>/auth/github/callback` (an OAuth App allows a single callback URL).

Run the **Deploy** workflow once so the image exists (its deploy job will fail until the
app is created; that is expected). Then create a GitHub personal access token
(**classic**: fine-grained tokens do not work with the container registry) with only
`read:packages`, so Azure can pull the private image, and create the app:

```bash
az containerapp create \
  --name $APP --resource-group $RG --environment $ENVIRONMENT \
  --image ghcr.io/victoriacarbonell/garmin-mcp-connector:latest \
  --registry-server ghcr.io --registry-username victoriacarbonell --registry-password <READ_PACKAGES_TOKEN> \
  --ingress external --target-port 8000 \
  --min-replicas 0 --max-replicas 1 --cpu 0.25 --memory 0.5Gi \
  --secrets garmin-key=<GARMIN_KEY> signing-key=<SIGNING_KEY> github-client-secret=<GITHUB_CLIENT_SECRET> \
  --env-vars \
    GARMIN_PERSONAL_API_KEY=secretref:garmin-key \
    GARMIN_MCP_SIGNING_KEY=secretref:signing-key \
    GITHUB_CLIENT_SECRET=secretref:github-client-secret \
    GITHUB_CLIENT_ID=<GITHUB_CLIENT_ID> \
    GITHUB_ALLOWED_USER_ID=<NUMERIC_ID> \
    GARMIN_MCP_PUBLIC_URL=$PUBLIC_URL
```

Type the secrets in a terminal you trust and clear the shell history afterwards, or set
them in the Azure Portal (Container App > Secrets) instead.

`--min-replicas 0 --max-replicas 1` is what keeps the cost at zero when idle and bounded
when busy. One replica is also required by the design: authorization codes are tracked
in memory for their 60-second lifetime.

For later deployments, let GitHub Actions log in to Azure without a stored password
(OIDC): create an app registration with a federated credential for this repository,
give it the Contributor role on the resource group, and add to the repository:

- Secrets: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`
- Variables: `AZURE_CONTAINER_APP`, `AZURE_RESOURCE_GROUP`

### Budget alert

Azure Portal > Cost Management > Budgets > Add. Scope: the subscription. Amount: 1 EUR,
monthly. Alerts at 50 % and 100 % of actual cost, sent to your email. The alert only
notifies; it does not stop spending.

### Connecting a client

Give the client the URL `<PUBLIC_URL>/mcp`. It discovers the rest and opens the GitHub
login and the consent screen in a browser. In Claude this is done under Settings >
Connectors > Add custom connector. Steps for other clients have not been verified here.

## Maintenance

### The Garmin key expires _(not yet run)_

Garmin emails about a week before the key expires (30, 90, 180 days or 1 year, as chosen
when creating it). Symptom if missed: every tool fails with
`Garmin returned HTTP 401 ... The Garmin key may have expired`.

1. Garmin Connect Web > Personal API Key: delete the old key and create a new one.
2. Replace the secret and restart:

```bash
az containerapp secret set --name garmin-mcp --resource-group rg-garmin-mcp --secrets garmin-key=<NEW_KEY>
az containerapp revision restart --name garmin-mcp --resource-group rg-garmin-mcp \
  --revision $(az containerapp revision list --name garmin-mcp --resource-group rg-garmin-mcp --query "[0].name" -o tsv)
```

Clients stay connected: the Garmin key and the clients' tokens are independent.
Locally, just edit `.env` and restart.

### The registry token expires _(not yet run)_

Azure pulls the private image with the `read:packages` token every time the app starts
from zero. If the token expires, the running app keeps working, but the next cold start
fails to pull the image and the app stays down. GitHub emails before the token expires.

1. GitHub > Settings > Developer settings > Personal access tokens (classic): regenerate
   the token, keeping only `read:packages`.
2. Give it to Azure:

```bash
az containerapp registry set --name garmin-mcp --resource-group rg-garmin-mcp \
  --server ghcr.io --username victoriacarbonell --password <NEW_READ_PACKAGES_TOKEN>
```

### Logging every client out

Replace `signing-key` the same way as above with a newly generated value. Every client
must authorize again. Do this if a device with a connected client is lost.

### Changing the allowed GitHub account

Update `GITHUB_ALLOWED_USER_ID`. Tokens issued to the previous account stop working
immediately.

### Updating dependencies

```bash
pip install -U -e ".[dev]" && pytest
```

The MCP SDK and the Garmin client are pinned to a major version in `pyproject.toml`.
Read their release notes before raising those bounds; the authorization code relies on
SDK internals described in `app.py`.

### Reading the logs

```bash
az containerapp logs show --name garmin-mcp --resource-group rg-garmin-mcp --follow
```

Expect lines such as `tool=list_activities outcome=ok ms=412`. Health data never
appears there; if it ever does, treat it as a bug.

## Terms of use

The Garmin Connect Personal API is for personal access to your own data, not for
applications serving other users. Read the terms shown when creating the key before
using this with any AI assistant; using a connector sends the returned data to that
assistant's provider.

## License and disclaimer

© Victoria Carbonell Sánchez. All rights reserved.

This repository is public as a sample of my work. It is a personal project that I run
for myself with my own Garmin key: it is not a product or a service, no hosted instance
is offered to anyone else, and no permission is granted to use, modify or distribute
the code.

Not affiliated with, endorsed by or sponsored by Garmin. "Garmin" and "Garmin Connect"
are trademarks of Garmin Ltd. or its subsidiaries.
