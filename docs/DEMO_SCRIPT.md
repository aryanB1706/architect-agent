# Five-Minute Demo Runbook

Assignment requirement: **a five-minute recorded walkthrough or a live
five-minute demonstration.**

This submission offers a **live five-minute demonstration on request** (no
recorded video included). Use this runbook as the exact script and checklist;
it also works unchanged if a recording is made later.

## 1. What the evaluator should see (and hear)

1. The GitHub repository and the problem Rkitect AI solves.
2. The architecture: workflow stages/agents, deterministic geometry tools,
   shared state, human approval, and explicit failure handling.
3. The live HTTPS API working: health, submit review, retrieve review,
   decisions guardrail, validation error.
4. Deterministic workflow behavior: evidence-grounded approval queue and resume,
   specialist failure isolation, and unsupported-claim handling.
5. Tests and the safety evaluation suite, plus the honest current boundary.

Do **not** run the live Groq script (`python -m scripts.demo_live_workflow`) in the
five-minute recording: the free-tier rate limit requires ~65 second pauses and
can overrun the time box. The deterministic demo and deployed API checks are
fast, offline-safe, and sufficient. The live Groq artifacts are already saved in
`docs/DEMO.md` and `docs/demo/`.

## 2. Pre-flight checklist (do this before joining or recording)

- [ ] **Rotate the Render `API_KEY`** if it was shared in a chat/screenshot, then
      keep the new value private.
- [ ] Confirm the live service is awake:
      `curl.exe -sS https://rkitect-ai.onrender.com/health` -> `200` with
      `"environment":"production"`. Free Render services may need ~1 minute to
      wake, so ping at least 2 minutes before starting.
- [ ] Confirm the latest commit is pushed to
      `https://github.com/aryanB1706/architect-agent` (`main`).
- [ ] Activate the virtual environment:
      `.\.venv\Scripts\Activate.ps1` and confirm `.\.venv\Scripts\python.exe`
      works.
- [ ] Set the API key in the terminal **before joining** so it is not shown:
      `$env:RKITECT_API_KEY = Read-Host -Prompt "API key"`
- [ ] Run the demo commands once as a rehearsal (see Section 5).
- [ ] Check that the architecture diagram opens:
      `docs/architecture-diagram.pdf` (also `docs/architecture-diagram.png`).
- [ ] Increase terminal font size (16-18 pt), close notifications, and hide
      `.env` and any browser tabs with secrets or personal data.
- [ ] If showing the API key header, never echo the actual value; use
      `$env:RKITECT_API_KEY`.

## 3. Recording setup (optional - only if a recording is made)

**Recommended tools (pick one):**

- **OBS Studio** (free, Windows/macOS/Linux): add a Display Capture scene,
  optional microphone, record to `.mp4` at 1080p.
- **Loom** (free tier): browser/desktop capture with simple sharing link.
- **Windows Game Bar**: press `Win + G` -> Capture -> record the active app.

**Recording tips:**

- Record 1080p, keep the video at **5:00 +/- 15 seconds**.
- Speak while executing commands; narrate what each output proves.
- Use a microphone if available; add captions only if quick.
- If a recording is made, upload it to **Google Drive** (Anyone with the link
  -> Viewer) or **YouTube Unlisted** and share the link with the evaluator.

## 4. Five-minute run sheet

| Time | Screen / action | Command or visual | Talking points |
|---|---|---|---|
| 0:00-0:30 | GitHub repository page | `https://github.com/aryanB1706/architect-agent` (README top) | "Rkitect AI reviews structured apartment plans. Deterministic geometry produces evidence, LLM agents reason only over that evidence, findings are grounded, and high-impact recommendations pause for human approval." |
| 0:30-1:20 | Architecture diagram | Open `docs/architecture-diagram.pdf` (or PNG) | Walk the three bands: **workflow stages/agents** (Brief Analyst -> uncertainty -> plan validation -> five parallel specialists -> synthesis -> approval gate), **shared services/tools** (LLM gateway, Shapely geometry kernel and evidence builder, grounding gate, decisions API), and **state/persistence/failure handling** (`ReviewState`, PostgreSQL app tables + LangGraph checkpoints, failure isolation, grounding quarantine). Mention `run_id = thread_id`. |
| 1:20-2:30 | Terminal - live API | `curl.exe -sS https://rkitect-ai.onrender.com/health` then `.\.venv\Scripts\python.exe -m scripts.demo_api_walkthrough` | Show `200` health in production. Then narrate each line: `202` queues a review and returns a `run_id`; `GET` returns the persisted run with the same ID; decisions return `409 review_not_awaiting_approval` because the queued run has not reached the approval gate; invalid plan returns `422 invalid_plan` with field details. Mention missing/invalid API key gives `401`/`403` and `/docs` is disabled in production. |
| 2:30-3:40 | Terminal - deterministic workflow | `.\.venv\Scripts\python.exe -m scripts.demo_workflow \| Select-Object -Last 35` | Point out: high-severity supported privacy finding enters the approval queue; the unsupported daylight finding is not queued; `interrupt()` -> human decision `accepted` -> status `completed`; second run isolates a specialist failure and preserves other findings; invalid plans fail at the boundary; unsupported claims are blocked by schema and workflow. Mention deterministic numbers from `docs/DEMO.md`: total room area 92.00 sqm, primary-bedroom direct access violation A2, dining clearance 200 mm vs 900 mm required, window daylight ratios unsupported. |
| 3:40-4:30 | Terminal - tests | `.\.venv\Scripts\python.exe -m pytest tests\unit\test_safety_evaluation_dataset.py tests\unit\test_failure_paths.py -q` then briefly open `AGENTS.md` | Show `24 passed`: 8 safety-evaluation tests covering 7 cases / 6 required categories (unsupported claims, missing dimensions, contradictions, low confidence, disagreements, approval) and 16 failure-path tests. Mention the full suite: 151 unit tests pass and 5 PostgreSQL integration tests pass; `AGENTS.md` captures architecture rules, grounding invariants, and quality commands. |
| 4:30-5:00 | Wrap-up | Show `SUBMISSION.md` / `docs/DEVELOPMENT_LOG.md` briefly | Summarize: deployed on Render with managed PostgreSQL, HTTPS, API-key auth, startup migrations, safe error envelopes. State the honest current boundary: `POST /v1/reviews` queues runs, and a durable background worker that invokes the graph is the next step. Thank the viewer. |

## 5. Copy-paste rehearsal commands

Run from the repository root in PowerShell after setting
`$env:RKITECT_API_KEY` (the key value never appears in the command):

```powershell
# 1. Public health check
curl.exe -sS https://rkitect-ai.onrender.com/health

# 2. Five live API checks against the deployed service
.\.venv\Scripts\python.exe -m scripts.demo_api_walkthrough

# 3. Deterministic workflow demo (approval resume, failure isolation, unsupported claims)
.\.venv\Scripts\python.exe -m scripts.demo_workflow | Select-Object -Last 35

# 4. Safety evaluation + failure-path tests
.\.venv\Scripts\python.exe -m pytest tests/unit/test_safety_evaluation_dataset.py tests/unit/test_failure_paths.py -q
```

Expected highlights:

```text
[1/5] GET  /health -> 200 status=ok environment=production
[2/5] POST /v1/reviews -> 202 status=queued run_id=<uuid>
[3/5] GET  /v1/reviews/{run_id} -> 200 status=queued findings=0 approvals=0 traces=0
[4/5] POST /v1/reviews/{run_id}/decisions -> 409 error.code=review_not_awaiting_approval
[5/5] POST /v1/reviews (invalid plan) -> 422 error.code=invalid_plan
All live API checks passed against https://rkitect-ai.onrender.com
```

```text
== 4. Workflow run: approval queue and resume ==
status after workflow: awaiting_approval
approval queue: ['FND-privacy-demo-001']
unsupported daylight finding queued for approval: False
status after human decision: completed

== 5. Second run: specialist failure ==
status: completed
errors: [('specialist_daylight', 'specialist_failed')]
preserved findings: ['FND-privacy-demo-002']

== 7. Unsupported claim handling ==
schema block: Value error, unsupported findings cannot be marked as verified
workflow block: unsupported findings are excluded from the approval queue
```

```text
24 passed in ~8s
```

## 6. Live five-minute demonstration notes (default format)

Use the same run sheet and pre-flight steps, with these adjustments:

- Join 5 minutes early, share the repository/terminal/diagram windows, and run
  the health check before sharing so the free instance is warm.
- Keep `docs/API_TESTING.md` and `docs/DEMO_SCRIPT.md` open for fallback
  commands if a command fails.
- If the network or Render is slow, switch to the offline deterministic demo
  (`python -m scripts.demo_workflow`) and open the saved artifacts in
  `docs/DEMO.md` and `docs/demo/`; they need no network or LLM access.
- If asked for a raw curl request, run:
  ```powershell
  curl.exe -sS -X POST "https://rkitect-ai.onrender.com/v1/reviews" `
    -H "X-API-Key: $env:RKITECT_API_KEY" `
    -H "Content-Type: application/json" `
    --data-binary "@tests/fixtures/sample_plan.json"
  ```
- If asked for the approval success flow (`200`), explain the documented
  boundary: the graph and decisions service support `interrupt()` resume and are
  covered by tests (`tests/unit/test_approval_workflow.py` and the PostgreSQL
  integration test), while the public API currently queues runs and does not
  yet run a background worker. Show the deterministic demo's section 4 for the
  graph-level approval resume.

## 7. Troubleshooting

| Symptom | Fix |
|---|---|
| Health request hangs or returns `502`/`503` briefly | Render free instance is waking; wait 60 seconds and retry `/health`. |
| `Set RKITECT_API_KEY...` error from walkthrough | Set `$env:RKITECT_API_KEY` in the same terminal session; rerun. |
| `401`/`403` on live requests | API key in Render was rotated or copied with whitespace; copy the current `API_KEY` from Render Environment tab. |
| `python` command not found | Use `.\.venv\Scripts\python.exe` explicitly (as shown above) or activate the venv. |
| Output encoding looks garbled in PowerShell | Set `$env:PYTHONIOENCODING='utf-8'` before running scripts. |
| Recording runs over 5:30 | Trim the architecture narration and skip live curl; the walkthrough helper already covers the API checks. |

## 8. After the demo / submission

1. If a recording was made, upload it and set link access to "Anyone with the link".
2. Keep a backup copy locally and do not delete the Render service during the
   72-hour evaluation window.
3. Keep the Render `API_KEY` private and rotate it if it is ever exposed.
