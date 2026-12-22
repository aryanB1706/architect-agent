# Render Deployment Runbook

This runbook deploys Rkitect AI as a HTTPS FastAPI web service on Render with a
Render Postgres database, environment-only secrets, deployment-time Alembic
migrations, and the required public API endpoints:

- `GET /health`
- `POST /v1/reviews`
- `GET /v1/reviews/{run_id}`
- `POST /v1/reviews/{run_id}/decisions`

All endpoints are HTTPS-only at Render's edge; Render redirects HTTP requests to
HTTPS and terminates TLS before forwarding to the container over HTTP.

## Files used by Render

| File | Purpose |
|---|---|
| `render.yaml` | Blueprint defining the Docker web service, Render Postgres, health check, and non-secret environment variables. |
| `requirements-prod.txt` | Pinned production runtime dependencies only (no pytest/ruff/mypy). |
| `deploy/Dockerfile` | Production image using Python 3.12-slim, non-root user, production requirements, and health check. |
| `deploy/render-start.sh` | Render start command: `alembic upgrade head` followed by Uvicorn bound to `0.0.0.0:$PORT` with proxy headers. |
| `docs/RENDER_DEPLOYMENT.md` | This runbook, environment checklist, and verification curls. |

`requirements.txt` includes `requirements-prod.txt` for compatibility.
`requirements-dev.txt` adds test, lint, and type-check tools for local work.

## Render Blueprint deployment

1. Push the repository (including `render.yaml`, `requirements-prod.txt`, and
   `deploy/render-start.sh`) to the GitHub branch Render should deploy, normally
   `main`.
2. In the Render Dashboard, choose **New → Blueprint** and connect the
   `aryanB1706/architect-agent` repository on `main`. Render detects the root
   `render.yaml`.
3. Create the Blueprint. Render creates:
   - Web service `rkitect-ai` (Docker runtime, Singapore region, free plan,
     health check path `/health`).
   - Render Postgres `rkitect-ai-db` (Singapore region, PostgreSQL 17, free
     plan, database `rkitect`, user `rkitect`).
4. When Render prompts for the `sync: false` secrets, enter:
   - `API_KEY`: a new random long value generated locally, for example with
     `python -c "import secrets; print(secrets.token_urlsafe(48))"`. This value
     is required in the `X-API-Key` header on all `/v1` business endpoints.
   - `GROQ_API_KEY`: the Groq API key used by the LLM gateway.
   Never put either value in `render.yaml`, source code, logs, or commits.
5. Wait for the web service deploy to become **Live**. The container runs
   `/usr/local/bin/rkitect-start`, which executes `alembic upgrade head` and
   then starts `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers`.
   Check the deploy logs for the Alembic upgrade and `Uvicorn running on
   http://0.0.0.0:10000`.
6. Confirm the assigned HTTPS URL in the Render Dashboard. With this Blueprint
   it is expected to be `https://rkitect-ai.onrender.com`; if Render assigns a
   suffix because the subdomain is taken, use the URL shown in the Dashboard.
7. Run the verification commands below from an external machine (not from
   inside Render).

## Environment variable checklist

Blueprint-managed values are already in `render.yaml`. Secrets are flagged
`sync: false` and must be entered in Render; they are never committed.

| Variable | Source / value | Required | Notes |
|---|---|---|---|
| `APP_ENV` | `production` | Yes | Disables `/docs` and `/openapi.json`; enforces `ALLOWED_HOSTS`. |
| `APP_NAME` | `Rkitect AI` | Yes | Service name returned by `/health`. |
| `LOG_LEVEL` | `INFO` | Yes | Structured JSON logs in production; secrets are redacted. |
| `API_KEY` | Render secret, `sync: false` | Yes | Long random secret sent as `X-API-Key`. Never commit. |
| `API_KEY_REQUIRED` | `true` | Yes | Rejects missing/invalid API keys on business endpoints. |
| `ALLOWED_HOSTS` | `fromService: RENDER_EXTERNAL_HOSTNAME` | Yes | Only the service's actual Render hostname is accepted. |
| `CORS_ORIGINS` | empty | Yes | No cross-origin browser access unless explicitly configured. |
| `DATABASE_URL` | `fromDatabase: rkitect-ai-db.connectionString` | Yes | Internal Render Postgres connection string; overrides discrete `POSTGRES_*` settings. |
| `POSTGRES_SSLMODE` | `require` | Yes | Requires TLS for the database connection (Render internal connections support it). |
| `DB_ECHO` | `false` | No | Keep off in production to avoid query logging. |
| `DB_POOL_SIZE` | `5` | No | Async SQLAlchemy pool size. |
| `DB_MAX_OVERFLOW` | `10` | No | Async SQLAlchemy overflow limit. |
| `DB_POOL_RECYCLE_SECONDS` | `1800` | No | Recycle pooled connections. |
| `CHECKPOINT_SCHEMA` | `langgraph` | No | Schema for LangGraph checkpoint tables. |
| `GROQ_API_KEY` | Render secret, `sync: false` | Yes for live agents | Groq gateway credential. Never commit. |
| `GROQ_MODEL` | `llama-3.3-70b-versatile` | No | Model used through the shared gateway. |
| `GROQ_TEMPERATURE` | `0.1` | No | Structured-output temperature. |
| `GROQ_MAX_TOKENS` | `4096` | No | LLM output token limit. |
| `LLM_TIMEOUT_SECONDS` | `60` | No | Per-call timeout. |
| `LLM_MAX_RETRIES` | `3` | No | Transient network retry attempts. |
| `APPROVAL_REQUIRED_SEVERITIES` | `high,critical` | No | Severities that must be human-approved. |
| `APPROVAL_TTL_HOURS` | `72` | No | Approval window policy. |
| `SPECIALIST_CONCURRENCY` | `5` | No | Specialist fan-out concurrency setting. |
| `MAX_PLAN_BYTES` | `2000000` | No | Maximum plan request size. |
| `GROUNDING_MIN_EVIDENCE` | `1` | No | Minimum valid evidence IDs per finding. |
| `TRACE_RETENTION_DAYS` | `30` | No | Trace retention policy. |

For local Docker Compose, continue using the discrete `POSTGRES_HOST`,
`POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, and
optional `POSTGRES_SSLMODE` variables from `.env.example`. `DATABASE_URL` is
supported as a single-URL alternative and takes precedence when set.

## Production requirements

Install and build from the pinned production manifest:

```bash
pip install -r requirements-prod.txt
```

The Docker image installs `requirements-prod.txt` only; test and lint tooling
remain in `requirements-dev.txt`. No dev server or debug reload is used in
production. Uvicorn runs with proxy headers trusted and no default server
header, and docs/OpenAPI are disabled because `APP_ENV=production`.

## Database migrations during deployment

The Blueprint sets:

```yaml
dockerCommand: /usr/local/bin/rkitect-start
```

`deploy/render-start.sh` runs `alembic upgrade head` before exec'ing Uvicorn.
Alembic uses `DATABASE_URL` (or discrete `POSTGRES_*` variables) from the
environment and applies the migrations in `alembic/versions/`. The command is
idempotent, so restarts and redeploys are safe. If startup migration fails, the
deploy fails instead of serving against an outdated schema.

Render's separate `preDeployCommand` is only available on paid web services;
the Blueprint's Docker start command provides deployment-time migrations on
the free plan as well. On a paid plan you may move `alembic upgrade head` into
`preDeployCommand` and leave only Uvicorn in the start command.

## HTTPS and health checks

- Render issues and manages the TLS certificate for the `onrender.com`
  hostname and redirects HTTP to HTTPS. Always call the `https://` URL.
- Render performs health checks against `GET /health` on the container port
  provided via `PORT` (default `10000`). `/health` is public and returns
  `{"status":"ok","service":"Rkitect AI","environment":"production"}`.
- Errors from the API use the consistent envelope
  `{"error":{"code","message","details","run_id"}}`, including validation,
  database-unavailable (`503`), and unexpected (`500`) errors without leaking
  internals.

## Keeping the endpoint available for 72 hours

- A Free Render web service spins down after 15 minutes without inbound traffic
  and wakes on the next request (about one minute cold start). It remains
  reachable, but to avoid cold starts during an evaluation window, add an
  external uptime monitor that sends `GET /health` every 5–10 minutes, or move
  the web service to a paid plan.
- A Free Render Postgres database is available for 30 days after creation and
  then enters a 14-day upgrade grace period. It will not expire during the
  72-hour window, but upgrade or recreate it before the 30-day limit.
- Do not delete the Blueprint services, delete the database, or push a commit
  that fails the build during the availability window. Use `[skip render]` in
  commit messages for documentation-only changes if you want to avoid a
  redeploy.
- Keep `ALLOWED_HOSTS` aligned with the actual `onrender.com` hostname; the
  Blueprint self-reference to `RENDER_EXTERNAL_HOSTNAME` handles this
  automatically.
- Production only accepts requests with the deployed `API_KEY` on `/v1`
  endpoints. Store that secret securely and do not rotate it during the
  evaluation window unless necessary.

## Verification commands (external)

Set the deployed base URL and the API key from Render in your shell. The
commands below call the public HTTPS endpoint; run them from outside Render.

### 1. Health check

```bash
curl -fsS https://rkitect-ai.onrender.com/health
```

### 2. Submit a review (copy-paste-ready curl request)

Run this from the repository root so `tests/fixtures/sample_plan.json` is
available. Replace `https://rkitect-ai.onrender.com` with the URL shown in the
Render Dashboard if it differs, and replace `<RENDER_API_KEY_VALUE>` with the
`API_KEY` you entered in Render.

```bash
curl -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews" \
  -H "X-API-Key: <RENDER_API_KEY_VALUE>" \
  -H "Content-Type: application/json" \
  --data-binary @tests/fixtures/sample_plan.json
```

Expected: HTTP `202` with a JSON body containing `"status":"queued"` and a
`run_id` UUID.

### 3. Retrieve the review

```bash
curl -sS "https://rkitect-ai.onrender.com/v1/reviews/<RUN_ID>" \
  -H "X-API-Key: <RENDER_API_KEY_VALUE>"
```

Expected: HTTP `200` with the persisted review status and client brief.

### 4. Submit approval decisions

Use only when a run is in `awaiting_approval`; for a freshly queued run the API
correctly returns a `409` error envelope because there is no pending approval
item yet.

```bash
curl -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews/<RUN_ID>/decisions" \
  -H "X-API-Key: <RENDER_API_KEY_VALUE>" \
  -H "Content-Type: application/json" \
  -d '{"decisions":[{"finding_id":"<FINDING_ID>","decision":"accepted"}]}'
```

Expected for a valid pending approval: HTTP `200` with updated status. Expected
for a queued run or unknown finding: HTTP `409`/`404` with the standard error
envelope.

### 5. Failure-path checks

```bash
# Missing API key -> 401 error envelope
curl -sS -i https://rkitect-ai.onrender.com/v1/reviews/<RUN_ID>

# Invalid plan -> 422 error envelope
curl -sS -i -X POST "https://rkitect-ai.onrender.com/v1/reviews" \
  -H "X-API-Key: <RENDER_API_KEY_VALUE>" \
  -H "Content-Type: application/json" \
  -d '{}'

# Docs/OpenAPI are disabled in production -> 404
curl -sS -o /dev/null -w "%{http_code}\n" https://rkitect-ai.onrender.com/docs
```

## Rollback and troubleshooting

- Inspect **Logs** and **Events** in the Render service dashboard for build,
  migration, and runtime errors.
- If the deploy fails during startup, verify `DATABASE_URL` is linked to
  `rkitect-ai-db`, `POSTGRES_SSLMODE=require` is accepted by the database, and
  the database status is **Available**.
- If requests return `400 Invalid host header`, confirm `ALLOWED_HOSTS` matches
  the actual hostname. The Blueprint self-reference should keep this aligned;
  if you changed the service name, update the self-reference env var and
  redeploy.
- If a build fails, fix the issue and push again, or use **Manual Deploy →
  Deploy latest commit** / **Rollback** in Render.
- If a free web service appears slow after idle, wait for its cold start or
  configure an uptime ping as described above.
