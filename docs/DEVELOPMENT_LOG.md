# Rkitect AI - Development Log

This log records the implementation history, design decisions, verification
evidence, and known limitations of Rkitect AI. The authoritative history is the Git
log; this document explains what changed and why.

## 1. Build timeline

| Date | Commit | Milestone | Key changes |
|---|---|---|---|
| 2026-12-20 | `b8b0d87` | Project scaffold | FastAPI app factory, settings, Pydantic plan/brief schemas, SQLAlchemy base, Alembic setup, Docker/Caddy skeleton, health endpoint, initial tests. |
| 2026-12-21 | `159fbf7` | PostgreSQL persistence foundation | Async engine/session helpers, ORM models for reviews, findings, approval decisions, and traces, initial migration. |
| 2026-12-21 | `573dd64` | Review API foundation | API-key auth, error envelopes, JSON and multipart plan submission with byte limits, review/decision/trace endpoints, service layer. |
| 2026-12-21 | `a46459c` | Brief Analyst Agent | Shared LangChain/Groq gateway, Pydantic structured output, transient retries, one validation repair attempt, versioned extraction prompt, token accounting. |
| 2026-12-21 | `147323d` | Uncertainty Detection Agent | Deterministic checks for missing north/scale/window data, ambiguous room use, conflicting constraints, brief-versus-plan conflicts, unsupported assumptions, and clarification questions; optional semantic LLM pass with deterministic degradation. |
| 2026-12-21 | `526bf4a` | Deterministic geometry tools | Shapely tools for room dimensions/areas, adjacency, door connections, declared windows, furniture clearances, and plan validation; unit-bearing measurements and deterministic evidence IDs; LangChain tool adapters. |
| 2026-12-21 | `8465c31` | Specialist review agents | Five agents (circulation, daylight, privacy, furniture clearances, adjacency) with category-scoped evidence, versioned prompts, deterministic finding IDs, grounding validation, explicit assumptions, and approval enforcement. |
| 2026-12-21 | `23ab604` | Checkpointable LangGraph workflow | Parallel specialist fan-out with `Send`, error routing, `workflow_failed` path, typed state with deduplicating reducers, human-approval `interrupt()` / `Command(resume=...)`, execution traces. |
| 2026-12-21 | `1e8b359` | Synthesis hardening | Duplicate grouping, validated cross-agent disagreements, conflict escalation, policy guards, deterministic fallbacks for recommendations and clarifications. |
| 2026-12-21 | `85e28e1` | Human approval queue and status | Pending approval queue for supported high/critical or escalated findings, review status transitions, idempotent decision handling, row locking. |
| 2026-12-21 | `4e79a3a` | Persistence and traces | Repository layer and workflow runner persist structured brief, uncertainties, findings, synthesis, approvals, decisions, and sanitized traces idempotently. |
| 2026-12-21 | `b3376d6` | Failure-hardening pass | Explicit failure paths for LLM timeouts/repair, specialist isolation, invalid approval resume, database outage envelopes, checkpointed crash recovery, and strict log redaction. |
| 2026-12-22 | `34af23a` | Demo and safety evaluation suite | Original CC0 compact-apartment fixture, deterministic checks artifact, offline/live demo scripts, `docs/DEMO.md`, safety evaluation dataset with 7 cases across 6 required safety categories. |
| 2026-12-22 | `c5d064a` | Render deployment configuration | `render.yaml` Blueprint (Docker web + Render Postgres), production runtime requirements, startup migrations, `DATABASE_URL` support, trusted hosts/CORS, production error handling, deployment tests and runbook. |
| 2026-12-22 | `6e2d5f7` | Free-tier Render fix | Removed `maxShutdownDelaySeconds`, which Render rejects on free-tier services. |
| 2026-12-22 | `e6d3130` | Dockerfile fix | Replaced invalid Compose-style `CMD-SHELL` health-check syntax with Dockerfile `CMD`, unblocking the Render build. |
| 2026-12-22 | submission docs | Submission package | Architecture diagram (PNG/SVG/PDF), API testing assets (static OpenAPI, Postman collection), demo runbook, live API walkthrough helper, development log, and `SUBMISSION.md`. |

## 2. Key design decisions

| Decision | Why | Consequence |
|---|---|---|
| Deterministic geometry kernel emits `Evidence`; LLM agents only reason over and cite it | Prevents invented dimensions and makes measurements reproducible | Agents cannot compute metrics; unsupported claims are downgraded and excluded from approvals/report |
| Mandatory evidence grounding | Every finding must cite valid, category-matching evidence IDs | Missing, unknown, or mismatched citations mark a finding `unsupported` (`potential_risk`) and keep it out of the approval queue |
| Typed LangGraph state with explicit reducers | Nodes must be safe to retry and resume after interrupts | `merge_records` deduplicates findings, errors, traces, and tool calls by ID |
| Two PostgreSQL persistence planes | App tables serve API/audit queries; checkpoints hold in-flight graph state | `thread_id = run_id`; LangGraph owns checkpoint tables in the `langgraph` schema |
| Human approval uses `interrupt()` plus the decisions API | High-impact recommendations require explicit sign-off | No auto-approval; invalid or incomplete resume payloads fail safely with traces |
| One LLM gateway for every LLM call | Centralizes structured output, retry, repair, token accounting, and redaction | Geometry layer has no LLM dependency; tests use fake gateways with no network |
| `Send` fan-out for specialists | Parallel analysis and failure isolation | A failed specialist is recorded while other findings continue; run-level failures route to `workflow_failed` |
| Production disables `/docs` and `/openapi.json` | Reduces production attack surface per repository security rules | API documentation is supplied as a static OpenAPI snapshot and Postman collection; Swagger UI remains available locally in development |
| Startup migrations in `deploy/render-start.sh` | Render free services do not support `preDeployCommand` | `alembic upgrade head` runs before Uvicorn starts on every deploy |
| Secrets only from environment variables | No secrets in code, logs, prompts, fixtures, or commits | `.env` is gitignored; `.env.example` is the safe reference; Render secrets use `sync: false` |

## 3. Verification log (2026-12-22)

### Local quality gates

| Command | Result |
|---|---|
| `ruff check .` | Pass |
| `ruff format --check .` | Pass |
| `mypy app` | Pass - no issues in 70 source files |
| `pytest -m "not integration and not live"` | **151 passed, 5 deselected** (includes 2 walkthrough tests) |
| `pytest -m integration` (run earlier against local PostgreSQL) | **5 passed** |
| `pytest tests/unit/test_safety_evaluation_dataset.py -q` | **8 passed** (7 evaluation cases) |
| `pytest tests/unit/test_failure_paths.py -q` | **16 passed** |
| `render.yaml` schema validation against Render's official schema | Pass |
| `sh -n deploy/render-start.sh` (Git Bash) | Pass |
| Alembic current revision via `DATABASE_URL` override | `e7b6c1a0492d (head)` |

### Deployment smoke test (local production settings)

- `GET /health` returned `200` with production environment metadata.
- `/docs` and `/openapi.json` returned `404` in production mode.
- `Server` header was absent with `--no-server-header`.

### External live verification

Base URL: `https://rkitect-ai.onrender.com`

| Check | Result |
|---|---|
| `GET /health` | `200 OK`, `{"status":"ok","service":"Rkitect AI","environment":"production"}` |
| `http://` request | `301 Moved Permanently` to HTTPS |
| `/docs`, `/openapi.json` | `404 Not Found` (disabled in production) |
| Protected endpoint without key | `401 Unauthorized`, `missing_api_key` envelope |
| Protected endpoint with wrong key | `403 Forbidden`, `invalid_api_key` envelope |
| `POST /v1/reviews` with valid plan + key | `202 Accepted`, `status: queued`, persisted `run_id` returned |
| `GET /v1/reviews/{run_id}` with key | `200 OK`, same `run_id`, persisted state returned |
| `POST /v1/reviews/{run_id}/decisions` on queued run | `409 Conflict`, `review_not_awaiting_approval` envelope |
| `POST /v1/reviews` with invalid plan | `422 Unprocessable Entity`, `invalid_plan` envelope with field details |
| `python -m scripts.demo_api_walkthrough` | All 5 live API checks passed |

Observed live test run IDs: `a5de9596-9db7-44e1-a317-3744c6e57115` and
`a2ed29e0-dd95-45c3-9180-adcc0d794816`.

## 4. Debugging notes from deployment

1. **Render Blueprint validation failed on `services[0].maxShutdownDelaySeconds`** -
   the setting is not supported on free-tier services. Removed it from `render.yaml`
   (commit `6e2d5f7`).
2. **Docker build failed on `HEALTHCHECK`** - `CMD-SHELL` is Compose syntax and is
   rejected by BuildKit inside a Dockerfile. Replaced it with `CMD` (commit `e6d3130`).
3. **Docker is not installed locally** - image build verification relied on Render's
   build, Dockerfile syntax review, Render schema validation, shell syntax checks,
   and a local production Uvicorn smoke test.

## 5. Known limitations and next steps

- **Durable background worker:** `POST /v1/reviews` validates and persists a review
  with status `queued`, but the API is not yet connected to a worker that invokes the
  LangGraph graph. `execute_review_run()` and the full graph/approval/persistence/trace
  path exist and are tested, so new live runs remain `queued`; decisions therefore
  return `409` until a worker advances a run to `awaiting_approval`.
- **Free-tier availability:** Render free web services spin down after 15 minutes
  without traffic and cold-start on the next request; free PostgreSQL instances
  expire after 30 days. The 72-hour evaluation window needs an uptime ping on
  `/health` or a paid Starter web service.
- **Production docs disabled:** `/docs` and `/openapi.json` are intentionally off in
  production. Evaluators should use `docs/openapi.json`, the Postman collection, and
  the curl examples.
- **Scope boundaries:** no frontend, no image/plan raster parsing, no certified
  code-compliance or MEP engineering; daylight checks are explicit proxies that
  refuse unsupported claims when north, scale, or window dimensions are missing.

## 6. Secret-handling notes

- `.env` is ignored by Git; `.env.example` contains placeholders only.
- `render.yaml` marks `API_KEY` and `GROQ_API_KEY` as `sync: false`.
- Logging redacts API keys, tokens, database URLs, prompts, and raw plan payloads.
- The deployed `API_KEY` was shared in a private planning chat during testing; rotate
  it in the Render dashboard before sharing with evaluators and never commit it.
