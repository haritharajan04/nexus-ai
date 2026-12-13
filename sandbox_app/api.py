"""Inspectable Sandbox API layer for FinPulse Ops.

Provides a clean endpoint dispatch interface (`dispatch_api_request`) and endpoint
catalog (`list_api_endpoints`) so both the AI agent and the Bug Investigation UI
can inspect live API behavior against sandbox_ops.db and sandbox services.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sandbox_app.services.billing_service import summarize_account_fee
from sandbox_app.services.dashboard_service import get_collection_summary
from sandbox_app.services.dialer_service import attempt_outbound_call, load_compliance_rules
from sandbox_app.services.export_service import export_collections_csv

DEFAULT_SANDBOX_DB = Path(__file__).resolve().parent / "data" / "sandbox_ops.db"

API_CATALOG: list[dict[str, str]] = [
    {
        "method": "GET",
        "path": "/health",
        "description": "FinPulse Ops health check & compliance policy summary",
        "source": "sandbox_app/api.py",
    },
    {
        "method": "GET",
        "path": "/collections/dashboard",
        "description": "Collection recovered totals vs settlement reference (Params: zone, rollup_date)",
        "source": "sandbox_app/services/dashboard_service.py",
    },
    {
        "method": "POST",
        "path": "/dialer/call",
        "description": "Attempt outbound collection call (Params: agent_id, customer_id, local_hour)",
        "source": "sandbox_app/services/dialer_service.py",
    },
    {
        "method": "POST",
        "path": "/billing/late-fee",
        "description": "Calculate late fee for loan account (Params: account_id, days_overdue)",
        "source": "sandbox_app/services/billing_service.py",
    },
    {
        "method": "GET",
        "path": "/exports/collections.csv",
        "description": "Export customer collection records to CSV (Params: mask_pii)",
        "source": "sandbox_app/services/export_service.py",
    },
]


def list_api_endpoints() -> list[dict[str, str]]:
    """Return metadata for all sandbox API endpoints."""
    return API_CATALOG


def dispatch_api_request(
    method: str,
    path: str,
    params: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Execute a live in-process sandbox API call against sandbox_ops.db."""
    method_u = method.strip().upper()
    params = params or {}
    db = db_path or DEFAULT_SANDBOX_DB

    if method_u == "GET" and path == "/health":
        rules = load_compliance_rules()
        return {
            "status_code": 200,
            "body": {
                "service": "finpulse-ops-sandbox",
                "status": "healthy",
                "calling_window": rules.get("calling_window_display"),
                "csv_mask_phone_numbers": rules.get("csv_mask_phone_numbers"),
            },
        }

    if method_u == "GET" and path == "/collections/dashboard":
        summary = get_collection_summary(
            zone=params.get("zone"),
            rollup_date=params.get("rollup_date"),
            db_path=db,
        )
        return {"status_code": 200, "body": summary}

    if method_u == "POST" and path == "/dialer/call":
        result = attempt_outbound_call(
            agent_id=str(params.get("agent_id", "AGT-101")),
            customer_id=str(params.get("customer_id", "CUST-9001")),
            local_hour=int(params.get("local_hour", 20)),
            db_path=db,
        )
        status = 200 if result["allowed"] else 403
        return {"status_code": status, "body": result}

    if method_u == "POST" and path == "/billing/late-fee":
        account_id = str(params.get("account_id", "LN-1001"))
        days_overdue = int(params.get("days_overdue", 12))
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT * FROM loan_accounts WHERE id = ?", (account_id,)).fetchone()
            if not row:
                return {"status_code": 404, "body": {"error": f"Account {account_id} not found"}}
            return {"status_code": 200, "body": summarize_account_fee(dict(row), days_overdue)}
        finally:
            conn.close()

    if method_u == "GET" and path == "/exports/collections.csv":
        mask_pii = bool(params.get("mask_pii", True))
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT account_id, customer_name, phone, personal_email, zone, amount, status
                FROM collections_payments
                LIMIT 10
                """
            ).fetchall()
            csv_text = export_collections_csv([dict(r) for r in rows], mask_pii=mask_pii)
            return {"status_code": 200, "body": {"mask_pii": mask_pii, "csv_preview": csv_text}}
        finally:
            conn.close()

    return {"status_code": 404, "body": {"error": f"Unknown endpoint: {method_u} {path}"}}
