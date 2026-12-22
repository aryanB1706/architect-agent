"""Unit tests for the live API demo walkthrough helper (no network access)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import scripts.demo_api_walkthrough as walkthrough


def test_walkthrough_requires_api_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The demo helper refuses to run without an API key and never guesses one."""
    monkeypatch.delenv("RKITECT_API_KEY", raising=False)

    exit_code = walkthrough.main()

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "RKITECT_API_KEY" in captured.err


def test_walkthrough_prints_expected_flow_without_leaking_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The demo helper exercises health, submit, retrieve, decisions, and validation paths."""
    api_key = "unit-test-secret-key"
    run_id = "11111111-1111-1111-1111-111111111111"
    monkeypatch.setenv("RKITECT_API_KEY", api_key)
    monkeypatch.setenv("RKITECT_BASE_URL", "https://example.test/")

    calls: list[tuple[str, str, str | None, dict[str, Any] | None]] = []

    def fake_request_json(
        method: str,
        url: str,
        *,
        api_key: str | None = None,
        payload: dict[str, Any] | None = None,
        timeout: float = 90.0,
    ) -> tuple[int, dict[str, Any]]:
        del timeout
        calls.append((method, url, api_key, payload))
        if method == "GET" and url == "https://example.test/health":
            return 200, {"status": "ok", "environment": "production"}
        if method == "POST" and url == "https://example.test/v1/reviews" and payload:
            return 202, {"run_id": run_id, "status": "queued"}
        if method == "GET" and url == f"https://example.test/v1/reviews/{run_id}":
            return 200, {
                "run_id": run_id,
                "status": "queued",
                "findings": [],
                "approvals": [],
                "traces": [],
            }
        if method == "POST" and url == f"https://example.test/v1/reviews/{run_id}/decisions":
            return 409, {"error": {"code": "review_not_awaiting_approval"}}
        if method == "POST" and url == "https://example.test/v1/reviews" and payload == {}:
            return 422, {"error": {"code": "invalid_plan"}}
        raise AssertionError(f"Unexpected request: {method} {url}")

    monkeypatch.setattr(walkthrough, "request_json", fake_request_json)

    exit_code = walkthrough.main()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert run_id in captured.out
    assert "All live API checks passed" in captured.out
    assert api_key not in captured.out
    assert api_key not in captured.err
    sample_plan = json.loads(
        (Path(walkthrough.ROOT) / "tests" / "fixtures" / "sample_plan.json").read_text(
            encoding="utf-8"
        )
    )
    assert calls[1] == ("POST", "https://example.test/v1/reviews", api_key, sample_plan)
    assert calls[3][0] == "POST"
    assert calls[3][1].endswith(f"/v1/reviews/{run_id}/decisions")
