# Rkitect AI - Assignment Submission

I built Rkitect AI, an agentic architectural design review system. It takes a
structured JSON plan and a design brief, runs deterministic geometry analysis,
extracts a structured brief, detects uncertainties, runs five specialist review
agents in parallel, and produces evidence-grounded findings. High and critical
recommendations pause for human approval, and PostgreSQL stores run state,
decisions, and execution traces.

**Repository:** https://github.com/aryanB1706/architect-agent
**Live API:** https://rkitect-ai.onrender.com
**API docs:** [OpenAPI](docs/openapi.json) | [Postman](docs/postman_collection.json) | [Testing guide](docs/API_TESTING.md)
**Architecture:** [PDF](docs/architecture-diagram.pdf) | [PNG](docs/architecture-diagram.png) | [SVG](docs/architecture-diagram.svg)
**Demo:** live five-minute walkthrough on request, runbook in [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md)
**Evidence:** [tests](tests/) | [evaluation dataset](tests/fixtures/safety_evaluation_dataset.json) | [development log](docs/DEVELOPMENT_LOG.md) | [AGENTS.md](AGENTS.md)

---

## 1. Repository and setup

The repository is public and everything needed to run the project is in it. The
sample environment file is [`.env.example`](.env.example); it contains
placeholders only, and the real `.env` is gitignored.

### Local setup (PowerShell)

```powershell
git clone https://github.com/aryanB1706/architect-agent.git
cd architect-agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
Copy-Item .env.example .env
# Set PostgreSQL values and GROQ_API_KEY in .env. Do not commit .env.
alembic upgrade head
uvicorn app.main:app --reload
```

Bash:

```bash
git clone https://github.com/aryanB1706/architect-agent.git
cd architect-agent
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
cp .env.example .env
# Set PostgreSQL values and GROQ_API_KEY in .env. Do not commit .env.
alembic upgrade head
uvicorn app.main:app --reload
```

I used Python 3.12, PostgreSQL, and a Groq API key for live LLM calls. The
deterministic demos and the default test suite run without network access or a
Groq key. Docker Compose is an optional local path; the deployed service uses
the Render Blueprint in [`render.yaml`](render.yaml).

### Environment variables

| Variable | Purpose | Value / note |
|---|---|---|
| `APP_ENV` | Runtime mode | `development` locally, `production` on Render |
| `API_KEY` | `X-API-Key` auth for `/v1` endpoints | Long random secret, set in Render only |
| `API_KEY_REQUIRED` | Enables key checks | `true` in production |
| `ALLOWED_HOSTS` | Trusted hosts | Render hostname in production |
| `CORS_ORIGINS` | Optional CORS allowlist | Empty by default |
| `DATABASE_URL` | Database connection | Render Postgres connection string |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | Local PostgreSQL settings | Used when `DATABASE_URL` is unset |
| `GROQ_API_KEY` | LLM gateway credential | Set as a Render secret |
| `GROQ_MODEL` | Groq model | `llama-3.3-70b-versatile` |
| `GROUNDING_MIN_EVIDENCE` | Minimum valid evidence IDs per finding | `1` |
| `MAX_PLAN_BYTES` | Request size limit | `2000000` |
| `APPROVAL_REQUIRED_SEVERITIES` | Approval policy | `high,critical` |

No real key or database password is committed. Logs and traces redact API keys,
tokens, database URLs, prompts, and raw plans.

### Deployment

- [`render.yaml`](render.yaml) defines the Docker web service `rkitect-ai` and
  Render Postgres `rkitect-ai-db`.
- [`deploy/render-start.sh`](deploy/render-start.sh) runs `alembic upgrade head`
  before starting Uvicorn on `0.0.0.0:$PORT`.
- [`deploy/Dockerfile`](deploy/Dockerfile) uses `python:3.12-slim` with a
  non-root user and a health check.
- The full runbook is in [`docs/RENDER_DEPLOYMENT.md`](docs/RENDER_DEPLOYMENT.md).

---

## 2. Live endpoint

**Base URL:** https://rkitect-ai.onrender.com

```bash
curl -fsS https://rkitect-ai.onrender.com/health
```

Response:

```json
{"status":"ok","service":"Rkitect AI","environment":"production"}
```

`http://` requests redirect to HTTPS. `/docs` and `/openapi.json` are disabled in
production as a security choice, so the static OpenAPI and Postman files below
are the API documentation.

### API key

All `/v1` endpoints require `X-API-Key`. I share the current key privately with
the evaluator; it is not in the repository. If the key is ever exposed, I rotate
it in Render under **Environment** before the evaluation window.

### 72-hour availability

The Render Blueprint uses free plans. Free web services sleep after about 15
minutes without traffic, so I keep the service warm with a `/health` uptime ping
every 5 minutes for the evaluation window. The free PostgreSQL instance also has
a 30-day lifetime, so I check that it covers the full window.

### Checks I ran on 2026-12-22

| Check | Result |
|---|---|
| `GET /health` | `200 OK`, production environment |
| `http://` to `https://` | `301` redirect |
| `/docs` and `/openapi.json` | `404`, disabled in production |
| Protected endpoint without key | `401 missing_api_key` |
| Protected endpoint with wrong key | `403 invalid_api_key` |
| `POST /v1/reviews` with valid plan | `202`, `status: queued`, `run_id` returned |
| `GET /v1/reviews/{run_id}` | `200`, same run returned |
| Decision on a queued run | `409 review_not_awaiting_approval` |
| `POST /v1/reviews` with invalid plan | `422 invalid_plan` with field details |
| `python -m scripts.demo_api_walkthrough` | all 5 live checks passed |

---

## 3. API docs and ready-to-run curl

### Documentation

- **OpenAPI 3.1:** [`docs/openapi.json`](docs/openapi.json) has the full schema,
  paths, auth scheme, and error models. I import it into Postman or Swagger
  Editor when I need to inspect the contract.
- **Postman collection:** [`docs/postman_collection.json`](docs/postman_collection.json)
  contains health, submit review, get review, traces, and decisions requests. Set
  `base_url` and `api_key` in the collection variables.
- **Testing guide:** [`docs/API_TESTING.md`](docs/API_TESTING.md) lists every
  endpoint, status code, the error envelope, multipart upload, and cold-start
  notes.
- **Swagger UI:** off in production; run locally with `APP_ENV=development` and
  open `http://127.0.0.1:8000/docs`.

### Ready-to-run curl

Run this from the repository root so the fixture path resolves. Set
`RKITECT_API_KEY` in your shell to the key I shared privately.

```bash
curl -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews" \
  -H "X-API-Key: $RKITECT_API_KEY" \
  -H "Content-Type: application/json" \
  --data-binary @tests/fixtures/sample_plan.json
```

The response is `202 Accepted` with a `run_id` and `"status": "queued"`. Then
retrieve the run:

```bash
curl -sS "https://rkitect-ai.onrender.com/v1/reviews/$RUN_ID" \
  -H "X-API-Key: $RKITECT_API_KEY"
```

PowerShell (set `RKITECT_API_KEY` in the current session first):

```powershell
curl.exe -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews" `
  -H "X-API-Key: $env:RKITECT_API_KEY" `
  -H "Content-Type: application/json" `
  --data-binary "@tests/fixtures/sample_plan.json"
```

### Endpoints

| Method | Path | Auth | Success | Purpose |
|---|---|---|---|---|
| `GET` | `/health` | Public | `200` | Liveness and environment |
| `POST` | `/v1/reviews` | `X-API-Key` | `202` | Validate and queue a review |
| `GET` | `/v1/reviews/{run_id}` | `X-API-Key` | `200` | Persisted status, findings, approvals, decisions, traces |
| `GET` | `/v1/reviews/{run_id}/traces` | `X-API-Key` | `200` | Sanitized execution traces |
| `POST` | `/v1/reviews/{run_id}/decisions` | `X-API-Key` | `200` | Approval decisions while a run is `awaiting_approval` |

Errors use the envelope `{"error":{"code","message","details","run_id"}}`. The
full list of codes is in [`docs/API_TESTING.md`](docs/API_TESTING.md).

---

## 4. Demo

I will give a live five-minute walkthrough on request. The runbook with exact
commands, narration points, and expected output is in
[`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md).

The walkthrough covers:

1. The repository and what Rkitect AI does.
2. The architecture diagram and the main design decisions.
3. Live API checks: health, submit `202`, retrieve `200`, decisions guardrail
   `409`, invalid plan `422`.
4. The deterministic workflow demo: approval queue and resume, specialist failure
   isolation, invalid-plan rejection, and unsupported-claim blocking.
5. The safety evaluation suite and the failure-path tests.
6. Current limitations and what I would build next.

The evaluator can run the same API checks independently after setting
`RKITECT_API_KEY` in the current PowerShell session:

```powershell
.\.venv\Scripts\python.exe -m scripts.demo_api_walkthrough
```

---

## 5. Architecture

**Diagram:** [PDF](docs/architecture-diagram.pdf) | [PNG](docs/architecture-diagram.png) |
[SVG](docs/architecture-diagram.svg) | reading notes:
[`docs/ARCHITECTURE_DIAGRAM.md`](docs/ARCHITECTURE_DIAGRAM.md)

![Rkitect AI architecture diagram](docs/architecture-diagram.png)

The single page shows:

- **Stages and agents:** API ingest, Brief Analyst, uncertainty detection, plan
  validation, five parallel specialists (circulation, daylight, privacy,
  furniture clearances, adjacency), coordinator synthesis, approval gate, and
  `interrupt()` / resume.
- **Tools:** shared LLM gateway, deterministic geometry kernel
  (`get_room_dimensions`, `calculate_room_area`, `get_adjacent_rooms`,
  `get_room_connections`, `get_window_information`,
  `calculate_furniture_clearance`, `validate_plan_geometry`), evidence builder,
  category evidence collectors, and the grounding gate.
- **State:** typed JSON-safe `ReviewState` with deduplicating reducers, plus
  PostgreSQL application tables and LangGraph checkpoint tables where
  `thread_id = run_id`.
- **Approval:** supported critical/high findings, findings that explicitly require
  approval, and escalated findings enter the queue.
  `POST /v1/reviews/{run_id}/decisions` resumes the graph with
  `Command(resume=...)`. Nothing is auto-approved.
- **Failure handling:** run-level failures route to `workflow_failed`; specialist
  failures are isolated and partial results are kept; LLM calls get transient
  retries and one structured-output repair; invalid approval resumes fail safely;
  unsupported citations are downgraded to `potential_risk` and excluded from
  approvals; every node emits `started`, `completed`, or `failed` traces.

The diagram also states the current boundary: `POST /v1/reviews` persists a
`queued` run, and `execute_review_run()` runs the graph in-process, but a durable
background worker is not wired to the API yet. New live runs therefore stay
`queued`, and decisions on them return `409` until a worker advances them to
`awaiting_approval`.

---

## 6. Evidence

### Tests

I ran the full verification suite on 2026-12-22:

```powershell
ruff check .
ruff format --check .
mypy app
.\.venv\Scripts\python.exe -m pytest -m "not integration and not live" -q
.\.venv\Scripts\python.exe -m pytest -m integration -q   # requires PostgreSQL
```

Results:

- `ruff check .`: pass
- `ruff format --check .`: pass
- `mypy app`: pass, 70 source files
- Unit and non-integration suite: **151 passed, 5 deselected**
- PostgreSQL integration suite: **5 passed**
- `tests/unit/test_safety_evaluation_dataset.py`: **8 passed**
- `tests/unit/test_failure_paths.py`: **16 passed**
- 156 tests collected across 17 unit modules and 3 integration modules

Relevant test files:

- [`tests/unit/test_deployment_config.py`](tests/unit/test_deployment_config.py)
- [`tests/unit/test_review_graph.py`](tests/unit/test_review_graph.py)
- [`tests/unit/test_approval_workflow.py`](tests/unit/test_approval_workflow.py)
- [`tests/integration/test_workflow_persistence.py`](tests/integration/test_workflow_persistence.py)

### Evaluation case

- [`tests/fixtures/safety_evaluation_dataset.json`](tests/fixtures/safety_evaluation_dataset.json)
  is a versioned dataset with **7 cases across 6 safety categories**:
  unsupported claims, missing dimensions, contradictory constraints,
  low-confidence findings, agent disagreements, and human approval requirements.
- [`tests/unit/test_safety_evaluation_dataset.py`](tests/unit/test_safety_evaluation_dataset.py)
  runs every case deterministically with mocked LLM responses, so it needs no
  network.
- [`tests/fixtures/demo_compact_two_bedroom.json`](tests/fixtures/demo_compact_two_bedroom.json)
  is an original CC0-1.0 two-bedroom plan with 6 rooms, about 92 sqm of measured
  area, a deliberate privacy/direct-access violation, a dining clearance failure
  (200 mm available vs 900 mm required), missing north and window dimensions, an
  ambiguous "Bedroom 2 / Study", and a storage gap.
- [`docs/DEMO.md`](docs/DEMO.md) and [`docs/demo/`](docs/demo/) contain the demo
  report and saved artifacts: `deterministic_checks.json`,
  `offline_workflow.txt`, `failure_paths.txt`, `unsupported_claim.txt`,
  `live_run.json`, and `persistence.txt`.
- Demo scripts:
  [`scripts/demo_workflow.py`](scripts/demo_workflow.py),
  [`scripts/demo_deterministic_checks.py`](scripts/demo_deterministic_checks.py),
  [`scripts/demo_live_workflow.py`](scripts/demo_live_workflow.py), and
  [`scripts/demo_api_walkthrough.py`](scripts/demo_api_walkthrough.py).

### Development log

[`docs/DEVELOPMENT_LOG.md`](docs/DEVELOPMENT_LOG.md) is a dated build timeline
linked to commits. It records design decisions, the verification log, deployment
debugging, known limitations, and secret-handling notes. `git log --oneline
--reverse` shows the implementation history.

### Agent instructions

[`AGENTS.md`](AGENTS.md) contains the rules I followed while building this:
layer boundaries, the deterministic geometry and LLM separation, mandatory
evidence grounding, Pydantic v2 boundaries, LangGraph interrupt and checkpoint
rules, PostgreSQL rules, API and security rules, verification commands, the
definition of done, and the current scaffold status.

### Other documents

- [`README.md`](README.md): project overview, setup, API, design decisions,
  testing, deployment.
- [`docs/RENDER_DEPLOYMENT.md`](docs/RENDER_DEPLOYMENT.md): Render runbook,
  environment checklist, and 72-hour notes.
- [`docs/API_TESTING.md`](docs/API_TESTING.md): API testing guide.
- [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md): five-minute demo runbook.
- [`docs/ARCHITECTURE_DIAGRAM.md`](docs/ARCHITECTURE_DIAGRAM.md): diagram notes.

### Known limitations

- **No durable background worker yet.** `POST /v1/reviews` validates and
  persists a `queued` run. The graph and `execute_review_run()` exist and are
  tested, but the API does not dispatch queued runs to a worker yet. A new live
  run stays `queued`, and decisions on it return `409`. The approval success path
  is shown in the deterministic demo and the tests.
- **Swagger is off in production** by security policy, so the static OpenAPI
  spec, Postman collection, and curl examples are the documentation.
- **Free Render tier:** idle spin-down after about 15 minutes and a 30-day free
  PostgreSQL lifetime. I keep the service warm for the evaluation window.
- **Analysis scope:** no image or raster plan parsing, no certified
  code-compliance or MEP review. Daylight checks are explicit proxies and refuse
  unsupported claims when data is missing.

Everything above is in the repository. I am happy to walk through it live.
