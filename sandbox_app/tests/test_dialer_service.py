"""Pytest suite for FinPulse Ops Outbound Dialer & Compliance Service (Scenario 3)."""

from __future__ import annotations

from pathlib import Path
import pytest

from sandbox_app.seed_sandbox import seed_sandbox_db
from sandbox_app.services.dialer_service import attempt_outbound_call


@pytest.fixture
def temp_sandbox_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "sandbox_dialer.db"
    seed_sandbox_db(db_file)
    return db_file


def test_dialer_blocks_after_7pm_compliance(temp_sandbox_db: Path, tmp_path: Path) -> None:
    """Outbound dialer must block calls at or after 19:00 local time."""
    res = attempt_outbound_call(
        agent_id="AGT-999",
        customer_id="CUST-999",
        local_hour=20,
        db_path=temp_sandbox_db,
        logs_path=tmp_path / "logs.jsonl",
    )
    assert res["allowed"] is False
    assert res["code"] == "CALL_BLOCKED_COMPLIANCE_WINDOW"


def test_dialer_allows_within_compliance_window(temp_sandbox_db: Path, tmp_path: Path) -> None:
    """Outbound dialer permits calls between 08:00 and 18:59."""
    res = attempt_outbound_call(
        agent_id="AGT-999",
        customer_id="CUST-999",
        local_hour=14,
        db_path=temp_sandbox_db,
        logs_path=tmp_path / "logs.jsonl",
    )
    assert res["allowed"] is True
    assert res["code"] == "OK"
