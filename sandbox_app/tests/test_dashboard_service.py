"""Pytest suite for FinPulse Ops Collection Dashboard Service (Bug #1)."""

from __future__ import annotations

from pathlib import Path
import pytest

from sandbox_app.seed_sandbox import seed_sandbox_db
from sandbox_app.services.dashboard_service import get_collection_summary, recompute_daily_rollups


@pytest.fixture
def temp_sandbox_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "sandbox_dashboard.db"
    seed_sandbox_db(db_file)
    return db_file


def test_dashboard_excludes_refunded_payments(temp_sandbox_db: Path) -> None:
    """Bug 1 (Scenario 1): West Zone total must equal settled PAID amount (100000.0), not 120000.0."""
    summary = get_collection_summary(zone="West", db_path=temp_sandbox_db)
    west = summary["dashboard_totals"][0]
    assert west["total_recovered"] == 100000.0, (
        f"Expected West Zone recovered=100000.0 (PAID only), got {west['total_recovered']}"
    )


def test_recompute_daily_rollups_matches_settlement(temp_sandbox_db: Path) -> None:
    """Daily rollups must only aggregate PAID transactions per zone."""
    rollups = recompute_daily_rollups(db_path=temp_sandbox_db)
    by_zone = {r["zone"]: r["total_amount"] for r in rollups}
    assert by_zone["West"] == 100000.0
    assert by_zone["North"] == 50000.0
    assert by_zone["South"] == 60000.0
