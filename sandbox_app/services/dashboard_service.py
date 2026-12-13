"""Collection Dashboard Service for FinPulse Ops.

Contains reproducible Bug #1 (Scenario 1):
`get_collection_summary` and `recompute_daily_rollups` include REFUNDED
transactions in recovered totals (`status IN ('PAID', 'REFUNDED')`),
inflating recovered amounts compared to settlement reports.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_SANDBOX_DB = Path(__file__).resolve().parent.parent / "data" / "sandbox_ops.db"


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path or DEFAULT_SANDBOX_DB))
    conn.row_factory = sqlite3.Row
    return conn


def get_collection_summary(
    zone: str | None = None,
    rollup_date: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Return collection totals by zone from collections_payments.

    BUG: Includes 'REFUNDED' alongside 'PAID' when computing recovered totals.
    """
    conn = _connect(db_path)
    try:
        clauses = ["status IN ('PAID', 'REFUNDED')"]  # BUG: should only count 'PAID'
        params: list[Any] = []
        if zone:
            clauses.append("zone = ?")
            params.append(zone)
        if rollup_date:
            clauses.append("substr(collected_at, 1, 10) = ?")
            params.append(rollup_date)

        where_sql = " AND ".join(clauses)
        rows = conn.execute(
            f"""
            SELECT zone,
                   COUNT(*) AS tx_count,
                   ROUND(COALESCE(SUM(amount), 0), 2) AS total_recovered
            FROM collections_payments
            WHERE {where_sql}
            GROUP BY zone
            ORDER BY zone
            """,
            params,
        ).fetchall()

        settlement_rows = conn.execute(
            """
            SELECT zone,
                   COUNT(*) AS settled_count,
                   ROUND(COALESCE(SUM(amount), 0), 2) AS settled_amount
            FROM collections_payments
            WHERE status = 'PAID'
            GROUP BY zone
            ORDER BY zone
            """
        ).fetchall()

        return {
            "zone_filter": zone,
            "date_filter": rollup_date,
            "dashboard_totals": [dict(r) for r in rows],
            "settlement_reference": [dict(r) for r in settlement_rows],
        }
    finally:
        conn.close()


def recompute_daily_rollups(db_path: Path | None = None) -> list[dict[str, Any]]:
    """Recompute daily_rollups table from collections_payments.

    BUG: Double-counts REFUNDED transactions in daily_rollups.
    """
    conn = _connect(db_path)
    try:
        conn.execute("DELETE FROM daily_rollups")
        conn.execute(
            """
            INSERT INTO daily_rollups (rollup_date, zone, total_amount, tx_count)
            SELECT substr(collected_at, 1, 10) AS rollup_date,
                   zone,
                   ROUND(SUM(amount), 2) AS total_amount,
                   COUNT(*) AS tx_count
            FROM collections_payments
            WHERE status IN ('PAID', 'REFUNDED')
            GROUP BY substr(collected_at, 1, 10), zone
            """
        )
        conn.commit()
        rows = conn.execute(
            "SELECT rollup_date, zone, total_amount, tx_count FROM daily_rollups ORDER BY rollup_date, zone"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
