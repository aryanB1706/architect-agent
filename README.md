# Rkitect AI

Agentic AI architectural design review system. Rkitect AI accepts a structured JSON geometry plan and design brief, runs deterministic geometry analysis, coordinates five specialist review agents (circulation, daylight, privacy, furniture clearances, adjacency), detects uncertainty and contradictions, resolves cross-agent conflicts, pauses for human approval on major recommendations, and produces an evidence-grounded report with persistent state and execution traces.

**Status:** PostgreSQL persistence, plan and review APIs, deterministic geometry/evidence tools, the Brief Analyst, uncertainty detection, five grounded specialist agents, coordinator synthesis, and a checkpointable LangGraph review workflow are implemented. The workflow supports parallel specialist fan-out, failure isolation, run-level failure routing, execution traces, and a validated human-approval interrupt/resume path. The API currently persists queued reviews but is not yet connected to a background runner that invokes this graph.

**Assignment submission package:** [`SUBMISSION.md`](SUBMISSION.md) indexes the repository setup and environment reference, live endpoint and 72-hour availability notes, static OpenAPI/Postman docs with a ready-to-run curl request, five-minute demo runbook, architecture diagram, and evidence (tests, evaluation case, development log, and `AGENTS.md`). Live deployment: https://rkitect-ai.onrender.com.

## Scope

In scope:

- Structured JSON plan input: rooms, walls, doors, windows, furniture, constraints, adjacency requirements, and a design brief.
- Deterministic geometry metrics converted into ID-addressable evidence records.
- Structured brief extraction using Groq with a Llama model.
- Uncertainty and contradiction detection.
- Five specialist review agents coordinated through LangGraph.
- Conflict detection and evidence-weighted conflict resolution.
- Human approval gates for major recommendations.
- PostgreSQL persistence, run IDs, and execution traces.
- HTTPS API deployment.

Out of scope for now:

- Frontend or UI.
- Computer vision, image parsing, or plan raster analysis.
- Certified code-compliance review or structural/MEP engineering.
- Full daylight simulation. Daylight checks are explicit proxies.

## Architecture

A one-page diagram covering workflow stages and agents, deterministic tools, shared state, human approval, and failure handling is available as [`PNG`](docs/architecture-diagram.png), [`SVG`](docs/architecture-diagram.svg), and [`PDF`](docs/architecture-diagram.pdf), with reading notes in [`docs/ARCHITECTURE_DIAGRAM.md`](docs/ARCHITECTURE_DIAGRAM.md). The simplified flow below summarizes the pipeline.

```mermaid
flowchart TD
    A[POST /api/v1/reviews<br/>JSON geometry + brief] --> B[Ingest and validate<br/>Pydantic v2, plan hash, run_id]
    B --> C[Brief extraction<br/>LLM structured output]
    B --> D[Deterministic geometry analysis<br/>Shapely metrics]
    D --> E[Evidence store<br/>ID-addressable records]
    C --> F[Uncertainty and contradiction detection]
    E --> F
    F --> G{Specialist fan-out}
    G --> H1[Circulation]
    G --> H2[Daylight]
    G --> H3[Privacy]
    G --> H4[Furniture clearances]
    G --> H5[Adjacency]
    H1 --> I[Coordinator<br/>normalize, dedupe, ground]
    H2 --> I
    H3 --> I
    H4 --> I
    H5 --> I
    I --> J[Conflict detector and resolver]
    J --> K{Major recommendations?}
    K -- yes --> L[Human approval interrupt]
    L --> M[Apply decisions]
    K -- no --> N[Final report]
    M --> N
    N --> O[(PostgreSQL<br/>run state, report, traces, approvals)]
```

### Architectural decisions

| Decision | Rationale | Consequence |
|---|---|---|
| Deterministic geometry kernel emits `Evidence`; LLM agents only reason over and cite it | Prevents hallucinated dimensions and makes analysis unit-testable | Agents cannot invent metrics; unsupported claims are rejected or quarantined |
| Evidence grounding is a mandatory gate | A finding without valid evidence must not reach approval or the final report | Grounding validator runs during coordination before conflict resolution |
| LangGraph state machine with PostgreSQL checkpointer | Explicit fan-out, retries, interrupts, and crash-safe resume | `run_id` is the LangGraph `thread_id`; nodes must be idempotent |
| Two persistence planes | App tables serve API and audit queries; LangGraph checkpoint tables hold in-flight graph state | Avoid duplicating graph state in application tables |
| Uncertainty and contradictions are first-class records | Ambiguous briefs and conflicting constraints are expected in design review | They feed specialist agents and appear in the final report |
| Coordinator and conflict resolver are separate from specialists | Specialists must not silently override each other | Cross-agent conflicts are explicit, evidence-weighted, and auditable |
| Human approval uses `interrupt()` plus an approval API | High-impact recommendations need explicit sign-off | Runs pause with `awaiting_approval`; decisions are stored as events |
| All Groq calls go through one gateway | Centralizes structured output, retries, timeouts, token accounting, and tracing | Easy to fake in tests and swap models |
| Async run lifecycle behind a runner boundary | API requests stay fast and runs survive process restarts via checkpoints | In-process runner now; durable queue for multi-instance production later |
| Container plus Caddy plus managed PostgreSQL | Automatic TLS and no direct public API exposure | API is only reachable through the HTTPS reverse proxy |

### Pipeline stages

1. **Ingest and validate** - Validate the JSON plan with Pydantic v2, enforce `MAX_PLAN_BYTES`, reject unsupported schema versions, compute `plan_hash`, create the `reviews` row, and use `run_id` as the graph thread ID.
2. **Brief extraction** - The Brief Analyst Agent calls Groq through the shared LangChain gateway with Pydantic structured output. It extracts required rooms and purposes, client preferences, functional requirements, apartment constraints, furniture requirements, success criteria, assumptions, unknowns, and source references while preserving the original brief verbatim. Missing details are marked `unknown`; malformed output gets one validation repair attempt and transient errors are retried with backoff. Extraction failure falls back to deterministic parsing and records an uncertainty.
3. **Geometry analysis** - Deterministic Shapely tools in `app/geometry/tools.py` compute room dimensions and areas, same-level room adjacency, door connections, declared window information, furniture clearances, and plan geometry validity. Measurements carry explicit units and become deterministic `Evidence` records; missing or invalid inputs produce warnings and unsupported flags instead of estimates. LangChain `StructuredTool` wrappers in `app/orchestration/geometry_tools.py` expose these tools to agents. Category-scoped deterministic evidence for specialist agents is collected in `app/geometry/specialist_evidence.py` without giving the geometry layer any LLM dependency. Additional metrics such as wall lengths and line-of-sight proxies remain planned.
4. **Uncertainty and contradiction detection** - Deterministic checks catch missing north angle, missing drawing scale/units, missing window sill heights, unresolved room references, conflicting adjacency or numeric constraints, ambiguous room usage, and brief-versus-plan conflicts. An optional LLM semantic pass reviews brief, structured brief, constraints, and plan data for additional missing, ambiguous, contradictory, unsupported, or clarification-required items. Each uncertainty records description, type, impact, confidence, clarification question, and source references; clarification questions are surfaced before high-confidence analysis. Each item carries source references.
5. **Specialist fan-out** - Five independent specialist agents in `app/agents/specialists/` each collect category-scoped deterministic evidence through `app/geometry/specialist_evidence.py`, call Groq through the shared gateway with a versioned category-specific prompt, and return Pydantic-validated `AgentFinding` records. Findings distinguish `verified` conditions from `potential_risk` findings, label assumptions explicitly, enforce human approval for configured severities, and validate evidence IDs against the supplied category evidence. Invalid citations mark a finding `unsupported` and downgrade it to `potential_risk`.
6. **Coordinator synthesis** - The coordinator summarizes supported findings, selects known finding IDs, and records only cross-agent disagreements whose finding and evidence references validate. Disagreements state tradeoffs and alternatives; unsupported references are dropped.
7. **Human approval** - Supported findings marked high/critical or explicitly requiring approval enter the queue. The graph pauses with `interrupt()` and resumes only after exactly one accepted/rejected decision is supplied for each pending finding. Findings are never auto-approved.
8. **Final report** - A full persisted report, conflict-resolution policy, and report/trace APIs remain planned.

### Specialist agents

| Agent | Evidence inputs | Example checks | Output |
|---|---|---|---|
| Circulation | Declared door widths, room connection counts, access graph | Narrow declared openings, rooms with a single declared connection, missing access evidence | Grounded circulation findings and recommendations |
| Daylight | Declared windows, window availability flags, orientation, north metadata, room geometry proxies, supported ratios | Missing height/sill/north data, unsupported window-to-floor ratios, proxy-based orientation limits | Grounded daylight findings with explicit data limitations |
| Privacy | Direct door relationships, room adjacency, declared windows and orientation | Bedroom opening directly onto living room, exposed windows described as potential risks | Grounded privacy findings and recommendations |
| Furniture clearances | Furniture containment, measured available clearance, supplied requirements, deterministic compliance status | Footprint outside room, clearance below requirement, unknown compliance | Grounded clearance findings and layout fixes |
| Adjacency | Adjacency requirements, shared boundaries, declared direct doors, requirement status | Missing required adjacency, prohibited direct access violations | Grounded adjacency findings and recommendations |

Every specialist receives structured-brief context, relevant uncertainties, deterministic warnings, and only evidence whose category matches its assigned category. Each prompt has its own version identifier. Agents never compute measurements in prompts: numeric statements may only repeat supplied evidence values, and missing daylight data cannot support a performance claim. Findings are assigned deterministic plan-scoped IDs and validated against the supplied evidence IDs before being returned.

### Evidence contract

Every evidence record is immutable and ID-addressable:

```json
{
  "id": "EV-DAYLIGHT-003",
  "category": "daylight",
  "subject_ids": ["room-living", "win-living-south"],
  "metric": "window_to_floor_area_ratio",
  "value": 0.13,
  "unit": "ratio",
  "method": "sum(window_area) / room_floor_area",
  "provenance": {
    "schema_version": "1.0",
    "plan_hash": "sha256:...",
    "engine": "app.geometry.tools@0.1.0"
  },
  "limitations": ["Proxy only; does not model external obstruction or sky exposure."]
}
```

`EvidenceBuilder` in `app/geometry/evidence_builder.py` derives deterministic evidence IDs from the canonical plan hash and measurement identity, so the same raw or validated plan produces the same evidence IDs.

### Deterministic geometry tools

| Tool | Behavior | Evidence categories |
|---|---|---|
| `get_room_dimensions` | Axis-aligned width and depth of a room polygon in `mm`, with bounding box. | `geometry` |
| `calculate_room_area` | Planar room polygon area in `mm^2`. | `geometry` |
| `get_adjacent_rooms` | Same-level rooms sharing a positive-length boundary, with shared lengths. Point contact is excluded. | `adjacency` |
| `get_room_connections` | Doors whose `connects` field includes the room, reporting the other space and door width. | `circulation` |
| `get_window_information` | Windows explicitly declared in the plan, optionally filtered by room. Missing height/sill data is reported as `None` with warnings; missing north remains `None`; no window locations are inferred. | `daylight`, `geometry` |
| `calculate_furniture_clearance` | Minimum planar distance from a furniture footprint to its room boundary, containment check, and comparison with `required_clearance_mm` when supplied. | `furniture_clearances` |
| `validate_plan_geometry` | Pydantic schema validation plus room polygon validity, same-level overlaps, opening attachment/width fit on walls, furniture containment, and missing orientation or optional dimensions. | `geometry` |

All tools accept a validated `ApartmentPlan` or raw plan mapping and return typed results with `supported`, `warnings`, `calculation` (including `unsupported`), and `evidence`. Missing or invalid core inputs fail explicitly rather than producing guessed measurements; missing optional requirements keep usable measurements but mark the affected calculation unsupported. `build_geometry_tools()` returns JSON-serializable LangChain `StructuredTool` adapters named exactly after the seven tools.

Grounding rules:

- Every finding must cite at least `GROUNDING_MIN_EVIDENCE` existing evidence IDs.
- Cited evidence must exist and match the finding category.
- Measurements in claims must be traceable to cited evidence values.
- Unsupported findings receive `grounding_status = "unsupported"`, are downgraded to `potential_risk`, and are excluded from approved recommendations and surfaced as limitations.
- Findings also carry `finding_type = "verified" | "potential_risk"` so deterministic facts remain distinguishable from proxy or assumption-based risks.
- Evidence IDs are deterministic within a plan hash and are never reused across runs.

### Data model (implemented)

ORM models live in `app/db/models.py` and use SQLAlchemy 2.0 typed mappings with UUID primary keys, timezone-aware timestamps, JSONB payloads, check constraints, and explicit indexes.

| Table | Purpose | Key fields |
|---|---|---|
| `reviews` | Review run and queryable status | `id` UUID PK, `run_id` UUID unique, `status`, `original_brief`, `plan_data` JSONB, `structured_brief` JSONB, `final_report` JSONB, `created_at`, `updated_at` |
| `agent_findings` | Specialist findings | `id`, `review_id` FK, `agent_name`, `category`, `severity`, `confidence`, `evidence` JSONB, `assumptions` JSONB, `recommendation`, `created_at` |
| `approval_decisions` | Human approval state per finding | `id`, `finding_id` FK unique, `decision` (`pending`/`accepted`/`rejected`), `decided_at` |
| `agent_traces` | Agent execution trace events | `id`, `review_id` FK, `agent_name`, `step_name`, `tool_name`, `status`, `latency_ms`, `error_message`, `created_at` |

Relationships and constraints:

- `Review` has many `AgentFinding` and many `AgentTrace` rows; deleting a review cascades to findings and traces.
- `AgentFinding` has one optional `ApprovalDecision`; deleting a finding cascades to its decision.
- Status, severity, confidence, decision, trace status, and latency values are protected by check constraints.
- Indexes cover `reviews(run_id)` unique, `reviews(status, created_at)`, finding lookup by review and agent/category, approval lookup by decision, and trace lookup by review with created time or agent name.

Session and transaction management live in `app/db/session.py`:

- `get_engine()` and `get_session_factory()` provide process-wide async SQLAlchemy resources with pool pre-ping and recycling.
- `get_db()` is the FastAPI dependency; it commits on success and rolls back on exception.
- `session_scope()` is the transactional context manager for services and background work.
- `transaction(session)` starts a transaction, or a nested savepoint when a transaction is already active.
- The FastAPI lifespan disposes the engine on shutdown.

LangGraph checkpoint tables live in a dedicated `langgraph` schema managed by `PostgresSaver`. Run statuses are `queued`, `running`, `awaiting_approval`, `completed`, `failed`, `cancelled`, and `expired`.

### Run lifecycle

- `POST /api/v1/reviews` validates the plan, inserts a `queued` run, and returns `202` with `run_id`.
- `execute_review_run()` in `app/services/runner.py` transitions the run to `running` and invokes the graph with `thread_id = run_id`.
- When approval is required, the graph interrupts and the run becomes `awaiting_approval`.
- `POST /api/v1/reviews/{run_id}/decisions` validates state, stores decisions, and returns the updated status.
- On completion, the report is stored and the run becomes `completed`.
- Run state transitions use row locking or optimistic version checks so concurrent approvals cannot double-resume a run.

### Error handling and traces

- Transient Groq and database errors use exponential backoff with `tenacity`.
- PostgreSQL connection failures return a `503` envelope with code `database_unavailable` and no connection details.
- Unexpected workflow crashes recover checkpointed partial state, so completed findings are preserved and the run is persisted as `failed`, never `completed`.
- Structured output validation failures get one repair attempt with the schema error, then the agent fails explicitly.
- Specialist failures are isolated: the error is recorded in `agent_errors`, the run continues with a partial report, and `degraded` is set. Failures are never silent.
- Every workflow node emits started, completed, or failed trace events with timing; trace payloads omit prompts, plan contents, and exception text.
- Fatal workflow failures set graph state status to `failed`; specialist failures are isolated and included in synthesis input.
- `build_review_graph()` accepts a checkpointer, and `postgres_checkpointer()` initializes the configured PostgreSQL saver. `run_id` is used as the LangGraph `thread_id`, enabling checkpoint resume after approval interrupts.
- Logs are structured JSON via `structlog`; secrets and raw plan payloads are not logged by default.

### API surface

| Method | Path | Purpose | Status |
|---|---|---|---|
| `GET` | `/health` | Liveness check | Implemented |
| `GET` | `/ready` | Readiness including database connectivity | Planned |
| `POST` | `/v1/reviews` | Validate a JSON plan or uploaded JSON file and queue a run | Implemented |
| `GET` | `/v1/reviews/{run_id}` | Return run status and available results | Implemented |
| `POST` | `/v1/reviews/{run_id}/decisions` | Record decisions for findings on an awaiting run | Implemented |
| `GET` | `/v1/reviews/{run_id}/report` | Final or partial report | Planned |
| `GET` | `/v1/reviews/{run_id}/traces` | Ordered execution events | Implemented |
| `POST` | `/v1/reviews/{run_id}/cancel` | Cancel a non-terminal run | Planned |

Swagger UI is available at `/docs` outside production; production disables `/docs` and `/openapi.json` for security. Static API documentation is provided in [`docs/API_TESTING.md`](docs/API_TESTING.md), [`docs/openapi.json`](docs/openapi.json), and the importable Postman collection [`docs/postman_collection.json`](docs/postman_collection.json). Business endpoints require `X-API-Key`; `/health` is public. Review submission accepts either `application/json` or `multipart/form-data` with a JSON file in the `file` field. Plans are validated against the Pydantic v2 schema and capped by `MAX_PLAN_BYTES`. Errors use `{ "error": { "code", "message", "details", "run_id" } }`.

The current review endpoint persists the validated plan and creates a `queued` run; it does not execute agents or transition the run automatically yet. The workflow is callable through `build_review_graph()`, `run_review()`, and `resume_review()` in `app/orchestration/graph.py`, and `execute_review_run()` persists every stage result, approval queue entry, decision, and trace to PostgreSQL. Durable background processing of queued runs remains future work.

The canonical paths are `/v1/...`; the same business routes are also available as hidden-schema `/api/v1/...` aliases for compatibility with the project API prefix convention.

### Input example

A full fixture is at `tests/fixtures/sample_plan.json`. Abbreviated shape:

```json
{
  "schema_version": "1.0",
  "project": { "id": "demo-apartment", "name": "Two-bedroom apartment", "units": "mm", "north_angle_deg": 0 },
  "brief": { "text": "Bright living area; kitchen open to living; private primary bedroom.", "goals": [] },
  "levels": [
    {
      "id": "L1",
      "elevation_mm": 0,
      "rooms": [{ "id": "room-living", "name": "Living", "type": "living", "polygon": [[0, 0], [5000, 0], [5000, 4200], [0, 4200]] }],
      "walls": [{ "id": "wall-living-south", "start": [0, 0], "end": [5000, 0], "thickness_mm": 200, "type": "exterior" }],
      "doors": [{ "id": "door-entry", "type": "entry", "wall_id": "wall-living-south", "position": [600, 0], "width_mm": 1000, "connects": ["exterior", "room-living"] }],
      "windows": [{ "id": "win-living-south", "room_id": "room-living", "wall_id": "wall-living-south", "position": [2800, 0], "width_mm": 1800, "orientation_deg": 180 }],
      "furniture": [{ "id": "furn-sofa", "room_id": "room-living", "type": "sofa", "footprint": [[800, 200], [3000, 200], [3000, 1100], [800, 1100]], "required_clearance_mm": 600 }]
    }
  ],
  "constraints": [],
  "adjacency_requirements": [],
  "metadata": {}
}
```

All coordinates and lengths are in millimetres. Room and furniture polygons are closed rings of `[x, y]` pairs without repeating the first point.

## Project layout

```text
.
├── app/
│   ├── main.py                      # FastAPI app factory and /health (implemented)
│   ├── worker.py                    # Future durable worker entry point
│   ├── api/v1/                      # FastAPI routers: reviews, approvals, traces
│   ├── core/                        # Settings (implemented), logging, errors, security
│   ├── schemas/                     # Pydantic v2: plan, brief, evidence, findings, review, trace
│   ├── geometry/                    # Deterministic geometry tools, metrics, evidence builder, specialist evidence collectors
│   ├── agents/                      # LLM gateway, brief extraction, uncertainty, specialists, coordinator, resolver
│   │   ├── specialists/             # circulation, daylight, privacy, furniture_clearances, adjacency (implemented)
│   │   └── prompts/                 # Versioned prompt templates
│   ├── orchestration/               # LangGraph state, graph, nodes, routing, checkpointer, geometry adapters
│   ├── db/                          # SQLAlchemy base (implemented), session, models, repositories
│   ├── services/                    # Review, approval, trace, grounding, runner services
│   └── observability/               # Trace events and structured telemetry
├── alembic/                         # Migration environment and versions
├── deploy/                          # Dockerfile, Render startup script, Caddy HTTPS configuration
├── scripts/                         # Verification helpers
├── tests/
│   ├── fixtures/sample_plan.json    # Structured geometry fixture
│   ├── unit/                        # Geometry, grounding, schema, routing tests
│   └── integration/                 # API, graph, and PostgreSQL tests
├── .env.example
├── AGENTS.md
├── docker-compose.yml
├── pyproject.toml
├── render.yaml                      # Render Blueprint (web service + Postgres)
├── requirements-prod.txt
├── requirements.txt
└── requirements-dev.txt
```

## Local development

PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload
```

Bash:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
cp .env.example .env
uvicorn app.main:app --reload
```

Ensure PostgreSQL is running, set the `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` values in `.env`, then run migrations:

```powershell
alembic upgrade head
```

The application builds the SQLAlchemy URL from those environment variables, or parses `DATABASE_URL` when it is set (useful on Render and other managed hosts). Credentials are never stored in code. The Docker Compose service passes the same variables to the API container with `POSTGRES_HOST=db`.

Verification commands:

```powershell
ruff check .
ruff format --check .
mypy app
pytest -m "not integration and not live"
```

`requirements-prod.txt` contains pinned production runtime dependencies. `requirements.txt` includes it for compatibility, and `requirements-dev.txt` adds test, lint, and type-check tooling. Versions were pinned from current PyPI releases at scaffold time; regenerate a lock file before production release.

## Demonstration

[`docs/DEMO.md`](docs/DEMO.md) walks through the compact two-bedroom apartment brief with
the original fixture [`tests/fixtures/demo_compact_two_bedroom.json`](tests/fixtures/demo_compact_two_bedroom.json)
(CC0-1.0). Reproduce the runs with:

```powershell
# Deterministic workflow demo: real geometry, uncertainty, graph, approval, failures.
python -m scripts.demo_workflow

# Regenerate the deterministic geometry artifact.
python -m scripts.demo_deterministic_checks

# Live Groq run: real agents, paced for the free-tier 8k TPM limit.
python -m scripts.demo_live_workflow

# Live deployed API walkthrough (set RKITECT_API_KEY first; no local DB needed).
python -m scripts.demo_api_walkthrough
```

[`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) is the five-minute recorded or live demonstration runbook with pre-flight checks, exact commands, expected outputs, and troubleshooting.

## Deployment (HTTPS)

### Render (managed PostgreSQL + HTTPS endpoint)

The repository includes a Render Blueprint (`render.yaml`), a production Docker runtime, startup migrations via `deploy/render-start.sh`, and a step-by-step runbook with the environment-variable checklist in [`docs/RENDER_DEPLOYMENT.md`](docs/RENDER_DEPLOYMENT.md).

At a high level:

1. Connect the GitHub repository to Render and create a Blueprint from `render.yaml`.
2. Provide `API_KEY` and `GROQ_API_KEY` when Render prompts for the `sync: false` secrets.
3. Render provisions the Docker web service and Render Postgres, injects `DATABASE_URL` from the database connection string, and runs `alembic upgrade head` before starting Uvicorn.
4. Verify `https://<service-name>.onrender.com/health` and the review API endpoints with the commands in the runbook.

Render terminates TLS and redirects HTTP to HTTPS automatically. Set `APP_ENV=production` (already in `render.yaml`) to disable Swagger/OpenAPI and enforce `ALLOWED_HOSTS` and CORS rules. Keep secrets in the Render dashboard, never in `render.yaml` or the repository.

### Docker Compose (self-hosted)

The deployment skeleton uses Docker Compose with PostgreSQL, the FastAPI container, and Caddy for automatic TLS.

1. Provision a host with a public DNS record pointing to it and open ports 80 and 443.
2. Copy `.env.example` to `.env` and set at least `DOMAIN`, `APP_ENV=production`, `API_KEY`, `GROQ_API_KEY`, `POSTGRES_PASSWORD`, and `ALLOWED_HOSTS`.
3. Build and start services: `docker compose up -d --build`.
4. Apply migrations before serving production traffic: `docker compose run --rm api alembic upgrade head`.
5. Verify `https://$DOMAIN/health`.

Production notes:

- Caddy obtains and renews certificates automatically for `DOMAIN`.
- The API port is not published directly; only Caddy exposes ports 80 and 443.
- Use a managed PostgreSQL service or a backed-up volume; set least-privilege database credentials.
- Run one API instance while the runner is in-process. Horizontal scaling requires the durable queue runner so two instances cannot execute the same run.
- Health and readiness checks, log shipping, trace retention jobs, and backups are required before production use.

## Testing strategy

- **Unit tests:** geometry metrics, evidence generation, grounding validation, schema validation, routing, prompt output contracts, and mocked-LLM specialist agent behavior.
- **Integration tests:** API endpoints, database models and transactions, and LangGraph flow against PostgreSQL with a fake LLM; marked `integration`.
- **Live tests:** small Groq smoke tests; marked `live` and never run by default.
- **Fixtures:** `tests/fixtures/sample_plan.json` exercises rooms, openings, furniture, constraints, adjacency requirements, and an intentional brief-versus-plan contradiction.
- **Safety evaluation dataset:** `tests/fixtures/safety_evaluation_dataset.json` pairs sample briefs with mocked LLM responses and expected safety behaviours for unsupported claims, missing dimensions, contradictory constraints, low-confidence findings, agent disagreements, and human approval; `tests/unit/test_safety_evaluation_dataset.py` executes every case deterministically.

No default test run should require network access or a Groq API key.

## Roadmap

1. Pydantic plan, brief, evidence, finding, and report schemas.
2. Deterministic geometry metrics and evidence builder with unit tests (core geometry tools, validation, evidence generation, and LangChain adapters implemented; additional proxy metrics remain).
3. Groq gateway, brief extraction, and uncertainty/contradiction detection.
4. Five specialist agents with category-scoped evidence, versioned prompts, and specialist-level grounding checks (implemented); coordinator-level grounding/service integration remains.
5. Coordinator, conflict detection, and conflict resolution.
6. LangGraph graph, PostgreSQL checkpointer, and human approval interrupt.
7. Repositories, services, API endpoints, and trace persistence (ORM models and the initial Alembic migration are in place).
8. Production hardening: durable queue runner, rate limits, retention jobs, observability, deployment runbook.
9. Evaluation fixtures and regression suite for review quality.
