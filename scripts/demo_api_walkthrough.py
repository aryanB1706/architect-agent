"""Live deployed API walkthrough for the five-minute Rkitect AI demonstration.

Uses only the Python standard library so it runs with the production dependencies.
Read ``RKITECT_BASE_URL`` (default: https://rkitect-ai.onrender.com) and
``RKITECT_API_KEY`` from the environment; the API key is never printed.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PLAN_PATH = ROOT / "tests" / "fixtures" / "sample_plan.json"
DEFAULT_BASE_URL = "https://rkitect-ai.onrender.com"


def request_json(
    method: str,
    url: str,
    *,
    api_key: str | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 90.0,
) -> tuple[int, dict[str, Any]]:
    """Send one JSON request and return (status_code, decoded_body), including HTTP errors."""
    headers = {"Accept": "application/json"}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["X-API-Key"] = api_key
    request = Request(url, data=data, headers=headers, method=method)  # noqa: S310 - approved demo URL
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - approved demo URL
            body = response.read().decode("utf-8")
            return int(response.status), json.loads(body) if body else {}
    except HTTPError as exc:
        raw_body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw_body)
        except json.JSONDecodeError:
            parsed = {"raw": raw_body}
        return int(exc.code), parsed


def main() -> int:
    """Run the five live API checks and print a concise, demo-friendly transcript."""
    base_url = os.environ.get("RKITECT_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    api_key = os.environ.get("RKITECT_API_KEY", "").strip()
    if not api_key:
        print(
            "Set RKITECT_API_KEY to the Render API_KEY value, then rerun this walkthrough.",
            file=sys.stderr,
        )
        return 2

    plan = json.loads(SAMPLE_PLAN_PATH.read_text(encoding="utf-8"))
    checks: list[tuple[str, bool]] = []

    status, body = request_json("GET", f"{base_url}/health")
    checks.append(("GET /health is 200", status == 200 and body.get("status") == "ok"))
    print(
        f"[1/5] GET  /health -> {status} "
        f"status={body.get('status')} environment={body.get('environment')}"
    )

    status, body = request_json(
        "POST",
        f"{base_url}/v1/reviews",
        api_key=api_key,
        payload=plan,
    )
    run_id = body.get("run_id")
    submit_ok = status == 202 and body.get("status") == "queued" and isinstance(run_id, str)
    checks.append(("POST /v1/reviews is 202 with a run_id", submit_ok))
    print(f"[2/5] POST /v1/reviews -> {status} status={body.get('status')} run_id={run_id}")

    if isinstance(run_id, str) and run_id:
        status, body = request_json("GET", f"{base_url}/v1/reviews/{run_id}", api_key=api_key)
        checks.append(
            (
                "GET review is 200 for the same run_id",
                status == 200 and body.get("run_id") == run_id,
            )
        )
        print(
            f"[3/5] GET  /v1/reviews/{{run_id}} -> {status} "
            f"status={body.get('status')} findings={len(body.get('findings', []))} "
            f"approvals={len(body.get('approvals', []))} traces={len(body.get('traces', []))}"
        )

        status, body = request_json(
            "POST",
            f"{base_url}/v1/reviews/{run_id}/decisions",
            api_key=api_key,
            payload={"decisions": [{"finding_id": str(uuid4()), "decision": "accepted"}]},
        )
        error_code = (body.get("error") or {}).get("code")
        checks.append(
            (
                "decisions on a queued run returns 409 review_not_awaiting_approval",
                status == 409 and error_code == "review_not_awaiting_approval",
            )
        )
        print(
            f"[4/5] POST /v1/reviews/{{run_id}}/decisions -> {status} "
            f"error.code={error_code} (expected 409 while the run is queued)"
        )
    else:
        checks.append(("run_id returned by POST /v1/reviews", False))
        print("[3/5] GET  /v1/reviews/{run_id} -> skipped (no run_id returned)")
        print("[4/5] POST /v1/reviews/{run_id}/decisions -> skipped (no run_id returned)")

    status, body = request_json(
        "POST",
        f"{base_url}/v1/reviews",
        api_key=api_key,
        payload={},
    )
    error_code = (body.get("error") or {}).get("code")
    checks.append(
        ("invalid plan returns 422 invalid_plan", status == 422 and error_code == "invalid_plan")
    )
    print(
        f"[5/5] POST /v1/reviews (invalid plan) -> {status} error.code={error_code} (expected 422)"
    )

    failed = [name for name, passed in checks if not passed]
    if failed:
        print("Unexpected results: " + "; ".join(failed))
        return 1
    print(f"All live API checks passed against {base_url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
