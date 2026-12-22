# Rkitect AI - Assignment Submission

| Item | Value |
|---|---|
| **Project** | Rkitect AI - evidence-grounded agentic architectural design review |
| **Repository** | https://github.com/aryanB1706/architect-agent (`main` branch) |
| **Live HTTPS endpoint** | https://rkitect-ai.onrender.com |
| **API key** | Supplied privately to the evaluator (never committed). Placeholder in commands: `<YOUR_API_KEY>` |
| **Architecture diagram** | [`docs/architecture-diagram.pdf`](docs/architecture-diagram.pdf) (also [`PNG`](docs/architecture-diagram.png), [`SVG`](docs/architecture-diagram.svg)) |
| **Five-minute demo recording** | `<PASTE_RECORDED_DEMO_LINK_HERE>` - runbook in [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) |
| **API docs** | [`docs/openapi.json`](docs/openapi.json), [`docs/postman_collection.json`](docs/postman_collection.json), [`docs/API_TESTING.md`](docs/API_TESTING.md) |
| **Development log** | [`docs/DEVELOPMENT_LOG.md`](docs/DEVELOPMENT_LOG.md) |
| **Agent instructions** | [`AGENTS.md`](AGENTS.md) |

> **Before submitting:** replace `<PASTE_RECORDED_DEMO_LINK_HERE>` with the
> unlisted/anyone-with-link recording URL, rotate the Render `API_KEY` if it was
> ever shared in chat or on screen, give the new key to the evaluator privately,
> and start the 72-hour availability measure described in Section 2.

---

## 1. Repository, setup instructions, and sample environment file

**Repository:** https://github.com/aryanB1706/architect-agent

Rkitect AI accepts structured JSON plan geometry plus a design brief, runs
deterministic Shapely geometry analysis, extracts a structured brief and
uncertainties, dispatches five parallel specialist review agents, synthesizes
evidence-grounded findings, and pauses high-impact recommendations for human
approval. PostgreSQL persists run state, approvals, and execution traces.

### Quick start (PowerShell)

```powershell
git clone https://github.com/aryanB1706/architect-agent.git
cd architect-agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
Copy-Item .env.example .env
# Edit .env: set PostgreSQL values and GROQ_API_KEY. Never commit .env.
alembic upgrade head
uvicorn app.main:app --reload
```

Bash equivalent:

```bash
git clone https://github.com/aryanB1706/architect-agent.git
cd architect-agent
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
cp .env.example .env
# Edit .env: set PostgreSQL values and GROQ_API_KEY. Never commit .env.
alembic upgrade head
uvicorn app.main:app --reload
```

Local prerequisites: Python 3.11+ (3.12 used in development), PostgreSQL, and a
`GROQ_API_KEY` for live LLM calls. Deterministic demos and the default test suite
need neither network access nor a Groq key. Docker Compose is an optional
self-hosted path (`docker compose up -d --build`); Render uses the Blueprint in
[`render.yaml`](render.yaml).

### Sample environment file

The safe, committed reference is [`.env.example`](.env.example). Real values
belong only in a local `.env` (ignored by Git via `.gitignore`) or in Render's
Environment dashboard. Key variables:

| Variable | Purpose | Example / notes |
|---|---|---|
| `APP_ENV` | Runtime mode | `development` locally; `production` on Render (disables `/docs` and `/openapi.json`) |
| `API_KEY` / `API_KEY_REQUIRED` | `X-API-Key` auth for `/v1` endpoints | Long random secret; `true` in production |
| `ALLOWED_HOSTS` | Trusted host enforcement in production | On Render: `fromService` `RENDER_EXTERNAL_HOSTNAME` |
| `CORS_ORIGINS` | Optional CORS allowlist | Empty by default |
| `DATABASE_URL` | Single database URL override (Render Postgres) | `postgresql://user:password@host:5432/db`; never commit real value |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_SSLMODE` | Discrete local PostgreSQL settings | Used when `DATABASE_URL` is unset |
| `GROQ_API_KEY` | LLM gateway credential | Blank locally if only deterministic paths are used; set as Render secret |
| `GROQ_MODEL` | Groq model name | `llama-3.3-70b-versatile` in Blueprint |
| `GROUNDING_MIN_EVIDENCE` | Minimum valid evidence IDs per finding | `1` default |
| `MAX_PLAN_BYTES` | Request size guard | `2000000` default |
| `APPROVAL_REQUIRED_SEVERITIES` | Approval policy | `high,critical` |

**Secret handling:** `.env` is gitignored; `.env.example` has placeholders only;
Render secrets use `sync: false`; logs/traces redact API keys, tokens, database
URLs, prompts, and raw plans. No real API key or database password is committed.

### Deployment summary

- Blueprint: [`render.yaml`](render.yaml) creates the Render Docker web service
  `rkitect-ai` and Render Postgres `rkitect-ai-db`.
- Startup: [`deploy/render-start.sh`](deploy/render-start.sh) runs
  `alembic upgrade head` before starting Uvicorn on `0.0.0.0:$PORT`.
- Container: [`deploy/Dockerfile`](deploy/Dockerfile) (`python:3.12-slim`,
  non-root user, health check).
- Full runbook: [`docs/RENDER_DEPLOYMENT.md`](docs/RENDER_DEPLOYMENT.md).

---

## 2. Live endpoint (HTTPS, available for at least 72 hours)

**Base URL:** https://rkitect-ai.onrender.com

```bash
curl -fsS https://rkitect-ai.onrender.com/health
```

Observed response: `200 OK`

```json
{"status":"ok","service":"Rkitect AI","environment":"production"}
```

`http://` requests return `301` to HTTPS. `/docs` and `/openapi.json` are
intentionally disabled in production; see Section 3 for static API docs.

### API key for the evaluator

All `/v1` endpoints require `X-API-Key: <API_KEY>`. Provide the evaluator the
current Render `API_KEY` through a private channel (submission form field or
private message), **not** in the repository. If the key was shared in chat or
on screen during development, rotate it first: Render Dashboard -> `rkitect-ai`
-> **Environment** -> `API_KEY` -> edit -> **Save Changes**.

### Keeping the endpoint available for 72 hours

The Blueprint currently uses Render's free plans. Free web services spin down
after ~15 minutes without traffic and cold-start on the next request; free
PostgreSQL instances expire 30 days after creation. Before starting the 72-hour
evaluation window, do **one** of the following:

- **Recommended (free):** create an uptime monitor (for example UptimeRobot or
  cron-job.org) that sends `GET https://rkitect-ai.onrender.com/health` every
  5 minutes. This keeps the free web service warm and alerts on downtime.
- **Guaranteed (paid):** change the `rkitect-ai` web service plan from `free`
  to `starter` in Render (or in `render.yaml`) so idle spin-down does not occur.
- Ensure the free Postgres database is less than 30 days old for the whole
  evaluation window.

### Externally verified checks (2026-12-22)

| Check | Result |
|---|---|
| `GET /health` | `200 OK`, production environment |
| `http://` -> `https://` | `301 Moved Permanently` |
| `/docs`, `/openapi.json` | `404 Not Found` (disabled in production) |
| Protected endpoint without key | `401` `missing_api_key` |
| Protected endpoint with wrong key | `403` `invalid_api_key` |
| `POST /v1/reviews` valid plan + key | `202 Accepted`, `status: queued`, `run_id` returned |
| `GET /v1/reviews/{run_id}` | `200 OK`, same `run_id` and persisted review returned |
| `POST /v1/reviews/{run_id}/decisions` (queued run) | `409` `review_not_awaiting_approval` error envelope |
| `POST /v1/reviews` invalid plan | `422` `invalid_plan` with field details |
| `python -m scripts.demo_api_walkthrough` | all 5 live checks passed |

Observed live run IDs: `a5de9596-9db7-44e1-a317-3744c6e57115` and
`a2ed29e0-dd95-45c3-9180-adcc0d794816`.

---

## 3. API test documentation and ready-to-run curl

### Documentation

- **OpenAPI 3.1 (static):** [`docs/openapi.json`](docs/openapi.json) - full
  schema, paths, auth scheme, and error models. Import into Postman, Swagger
  Editor, Insomnia, or Stoplight.
- **Postman collection:** [`docs/postman_collection.json`](docs/postman_collection.json)
  - import, set `base_url` and private `api_key` variables, then run health ->
  submit review -> get review -> traces -> decisions.
- **API testing guide:** [`docs/API_TESTING.md`](docs/API_TESTING.md) - all
  endpoints, status codes, error envelope, multipart upload, and cold-start notes.
- **Swagger UI:** disabled on the production deployment by security policy
  (`APP_ENV=production`); run locally with `APP_ENV=development` and open
  `http://127.0.0.1:8000/docs`.

### Ready-to-run curl request

Run from the repository root so the fixture path resolves. Replace
`<YOUR_API_KEY>` with the Render `API_KEY` value.

```bash
curl -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews" \
  -H "X-API-Key: <YOUR_API_KEY>" \
  -H "Content-Type: application/json" \
  --data-binary @tests/fixtures/sample_plan.json
```

Expected status: `202 Accepted`; response includes `"run_id"` and
`"status": "queued"`. Add `-i` to print the HTTP status line and headers.

PowerShell equivalent:

```powershell
$env:RKITECT_API_KEY = "<YOUR_API_KEY>"
curl.exe -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews" `
  -H "X-API-Key: $env:RKITECT_API_KEY" `
  -H "Content-Type: application/json" `
  --data-binary "@tests/fixtures/sample_plan.json"
```

Then retrieve the run:

```bash
curl -sS "https://rkitect-ai.onrender.com/v1/reviews/<RUN_ID>" \
  -H "X-API-Key: <YOUR_API_KEY>"
```

### Endpoint summary

| Method | Path | Auth | Success | Notes |
|---|---|---|---|---|
| `GET` | `/health` | Public | `200` | Liveness and environment |
| `POST` | `/v1/reviews` | `X-API-Key` | `202` | JSON or multipart plan upload; validates and queues run |
| `GET` | `/v1/reviews/{run_id}` | `X-API-Key` | `200` | Persisted status/findings/approvals/decisions/traces |
| `GET` | `/v1/reviews/{run_id}/traces` | `X-API-Key` | `200` | Sanitized execution traces |
| `POST` | `/v1/reviews/{run_id}/decisions` | `X-API-Key` | `200` | Approval decisions; valid only while `awaiting_approval` |

API errors use the envelope
`{"error":{"code","message","details","run_id"}}`. See
[`docs/API_TESTING.md`](docs/API_TESTING.md) for all codes (`401`, `403`,
`404`, `409`, `413`, `415`, `422`, `500`, `503`).

---

## 4. Five-minute demo

**Recorded walkthrough link:** `<PASTE_RECORDED_DEMO_LINK_HERE>`

The step-by-step runbook, narration points, exact commands, expected outputs,
recording tools, and live-demo fallback are in
[`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md). The five minutes cover:

1. Repository and project purpose (`README.md`).
2. One-page architecture diagram (`docs/architecture-diagram.pdf`).
3. Live deployed API checks (`python -m scripts.demo_api_walkthrough`):
   health, submit `202`, retrieve `200`, decisions guardrail `409`, invalid
   plan `422`.
4. Deterministic workflow demo (`python -m scripts.demo_workflow`):
   evidence-grounded approval queue and resume, specialist failure isolation,
   invalid-plan rejection, and unsupported-claim blocking.
5. Tests and safety evaluation suite (24 passed: 7 evaluation cases across 6
   safety categories plus 16 failure-path tests).
6. Evidence, honest known limitations, and wrap-up.

A dependency-free live API check can be run by the evaluator at any time:

```powershell
$env:RKITECT_API_KEY = "<YOUR_API_KEY>"
.\.venv\Scripts\python.exe -m scripts.demo_api_walkthrough
```

---

## 5. Architecture (one compact diagram)

**Files:** [`docs/architecture-diagram.pdf`](docs/architecture-diagram.pdf) |
[`docs/architecture-diagram.png`](docs/architecture-diagram.png) |
[`docs/architecture-diagram.svg`](docs/architecture-diagram.svg) | reading notes:
[`docs/ARCHITECTURE_DIAGRAM.md`](docs/ARCHITECTURE_DIAGRAM.md)

![Rkitect AI architecture diagram](docs/architecture-diagram.png)

The single-page diagram shows:

- **Workflow stages and agents:** API Ingest -> Brief Analyst -> Uncertainty
  Detection -> Plan Validation -> Specialist Agents (circulation, daylight,
  privacy, furniture clearances, adjacency; parallel `Send` fan-out) ->
  Coordinator Synthesis -> Approval Gate -> `interrupt()` / resume.
- **Tools:** shared LLM gateway, deterministic geometry kernel
  (`get_room_dimensions`, `calculate_room_area`, `get_adjacent_rooms`,
  `get_room_connections`, `get_window_information`,
  `calculate_furniture_clearance`, `validate_plan_geometry`), deterministic
  evidence builder and category evidence collectors, evidence/grounding gate.
- **State and persistence:** typed JSON-safe `ReviewState` with deduplicating
  reducers; PostgreSQL application tables plus LangGraph checkpoint tables
  (`thread_id = run_id`).
- **Approval:** supported critical/high, `requires_human_approval`, or escalated
  findings enter the approval queue; `POST /v1/reviews/{run_id}/decisions`
  resumes via `Command(resume=...)`; never auto-approved.
- **Failure handling:** run-level failures route to `workflow_failed`;
  specialist failure is isolated with partial results preserved; LLM transient
  retries plus one structured-output repair; invalid approval resume fails
  safely; unsupported citations are downgraded to `potential_risk` and
  excluded from approvals; every node emits `started`/`completed`/`failed`
  traces; consistent API error envelopes.

**Current implementation boundary stated in the diagram:** the API persists new
reviews as `queued`; `execute_review_run()` invokes the graph in-process and is
covered by tests, but a durable background worker is not yet wired to the API.
Consequently new live runs stay `queued`, and decisions on them return `409`
until a worker advances them to `awaiting_approval`.

---

## 6. Evidence

### Tests

```powershell
ruff check .
ruff format --check .
mypy app
.\.venv\Scripts\python.exe -m pytest -m "not integration and not live" -q
.\.venv\Scripts\python.exe -m pytest -m integration -q   # requires PostgreSQL
```

Recorded results on 2026-12-22:

- `ruff check .` - pass
- `ruff format --check .` - pass
- `mypy app` - pass (`70 source files`)
- Unit/non-integration suite - **151 passed, 5 deselected**
- PostgreSQL integration suite (run earlier against local PostgreSQL) -
  **5 passed**
- Targeted evidence: `tests/unit/test_safety_evaluation_dataset.py` -> **8
  passed**; `tests/unit/test_failure_paths.py` -> **16 passed**
- Test inventory: [`tests/`](tests/) (17 unit test modules plus 3 integration
  modules; 156 tests collected)
- Deployment/config tests: [`tests/unit/test_deployment_config.py`](tests/unit/test_deployment_config.py)
- Workflow and approval tests: [`tests/unit/test_review_graph.py`](tests/unit/test_review_graph.py),
  [`tests/unit/test_approval_workflow.py`](tests/unit/test_approval_workflow.py),
  [`tests/integration/test_workflow_persistence.py`](tests/integration/test_workflow_persistence.py)

### Evaluation case

- **Safety evaluation dataset:**
  [`tests/fixtures/safety_evaluation_dataset.json`](tests/fixtures/safety_evaluation_dataset.json)
  - versioned dataset with **7 cases across 6 required safety categories**
  (`unsupported_claim`, missing dimensions, contradictory constraints,
  low-confidence findings, agent disagreements, human approval requirements).
- **Executable evaluator:**
  [`tests/unit/test_safety_evaluation_dataset.py`](tests/unit/test_safety_evaluation_dataset.py)
  runs every case deterministically with mocked LLM responses (no network).
- **Compact two-bedroom demo case:** original CC0-1.0 fixture
  [`tests/fixtures/demo_compact_two_bedroom.json`](tests/fixtures/demo_compact_two_bedroom.json)
  - 6 rooms, ~92 sqm measured area, deliberate privacy/direct-access violation,
    dining clearance failure (200 mm available vs 900 mm required), missing
    north/window dimensions, ambiguous "Bedroom 2 / Study", storage gap.
- **Demo report and reproducible artifacts:**
  [`docs/DEMO.md`](docs/DEMO.md) and [`docs/demo/`](docs/demo/)
  (`deterministic_checks.json`, `offline_workflow.txt`, `failure_paths.txt`,
  `unsupported_claim.txt`, `live_run.json`, `persistence.txt`).
- **Scripts:** [`scripts/demo_workflow.py`](scripts/demo_workflow.py),
  [`scripts/demo_deterministic_checks.py`](scripts/demo_deterministic_checks.py),
  [`scripts/demo_live_workflow.py`](scripts/demo_live_workflow.py),
  [`scripts/demo_api_walkthrough.py`](scripts/demo_api_walkthrough.py).

### Development log

- [`docs/DEVELOPMENT_LOG.md`](docs/DEVELOPMENT_LOG.md) - dated build timeline
  linked to commits, design decisions, verification log (local + external),
  deployment debugging notes, known limitations, and secret-handling notes.
- Git history: `git log --oneline --reverse` shows the 16+ implementation
  commits from scaffold through deployment fixes and submission materials.

### Agent instructions

- [`AGENTS.md`](AGENTS.md) - repository rules for coding agents and
  contributors: layering boundaries, deterministic geometry/LLM separation,
  mandatory evidence grounding, Pydantic v2 boundaries, LangGraph interrupt /
  checkpoint rules, PostgreSQL rules, API rules, security rules, verification
  commands, definition of done, and current scaffold status.

### Additional supporting documents

- [`README.md`](README.md) - project overview, setup, API, design decisions,
  testing strategy, deployment.
- [`docs/RENDER_DEPLOYMENT.md`](docs/RENDER_DEPLOYMENT.md) - Render runbook,
  environment checklist, verification commands, 72-hour availability notes.
- [`docs/API_TESTING.md`](docs/API_TESTING.md) - API testing guide.
- [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) - five-minute demo runbook.
- [`docs/ARCHITECTURE_DIAGRAM.md`](docs/ARCHITECTURE_DIAGRAM.md) - diagram
  reading notes.

### Known limitations (stated transparently)

- **No durable background worker yet:** `POST /v1/reviews` validates and
  persists a `queued` run; the graph and `execute_review_run()` exist and are
  tested, but the API does not yet dispatch queued runs to a worker. Therefore a
  new live run remains `queued` and the decisions endpoint returns `409` for it;
  the approval success path is demonstrated in the deterministic demo and tests.
- **Production Swagger disabled:** per security policy `/docs` and
  `/openapi.json` are off in production; use the static OpenAPI spec, Postman
  collection, and curl examples.
- **Free Render tier:** idle spin-down after ~15 minutes and 30-day free
  PostgreSQL expiry; use an uptime ping or Starter plan for the 72-hour window.
- **Analysis scope:** no image/plan raster parsing, no certified code-compliance
  or MEP review; daylight checks are explicit proxies that refuse unsupported
  claims when data is missing.

---

## 7. Final submission checklist

- [ ] Rotate Render `API_KEY` (if ever exposed in chat/screen share) and give
      the new value privately to the evaluator.
- [ ] Paste the recorded demo link at the top and in Section 4 (access: anyone
      with the link), or confirm the live demonstration slot.
- [ ] Start the `/health` uptime monitor (or switch the web service to Starter)
      before the 72-hour evaluation window.
- [ ] Confirm the latest commit is pushed to `main` on GitHub.
- [ ] Verify `https://rkitect-ai.onrender.com/health` returns `200`.
- [ ] Submit: repository link, live endpoint URL, API key (private), static
      OpenAPI/Postman docs + curl request, demo video link, architecture
      diagram, and evidence links.
