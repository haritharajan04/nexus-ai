"""Outbound Dialer Service for FinPulse Ops.

Enforces RBI/TRAI calling hours compliance window from compliance_rules.json.
Used in Scenario 3 (After-7-PM call blocking is intentional compliance, NOT a bug).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SANDBOX_ROOT = Path(__file__).resolve().parent.parent
COMPLIANCE_CONFIG_PATH = SANDBOX_ROOT / "config" / "compliance_rules.json"
DEFAULT_SANDBOX_DB = SANDBOX_ROOT / "data" / "sandbox_ops.db"
DEFAULT_LOGS_PATH = SANDBOX_ROOT / "data" / "sandbox_logs.jsonl"


def load_compliance_rules(config_path: Path | None = None) -> dict[str, Any]:
    """Load compliance configuration from JSON."""
    path = config_path or COMPLIANCE_CONFIG_PATH
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def attempt_outbound_call(
    agent_id: str,
    customer_id: str,
    local_hour: int,
    db_path: Path | None = None,
    config_path: Path | None = None,
    logs_path: Path | None = None,
) -> dict[str, Any]:
    """Attempt an outbound collection call respecting the compliance calling window."""
    rules = load_compliance_rules(config_path)
    min_hour = int(rules.get("min_calling_hour_local", 8))
    max_hour = int(rules.get("max_calling_hour_local", 19))
    enforce = bool(rules.get("enforce_calling_window", True))

    now_iso = datetime.now(timezone.utc).isoformat()
    if enforce and not (min_hour <= local_hour < max_hour):
        outcome = "BLOCKED"
        block_reason = "CALL_BLOCKED_COMPLIANCE_WINDOW"
        message = (
            f"Outbound call blocked at local hour {local_hour:02d}:00. "
            f"Allowed window is {min_hour:02d}:00-{max_hour:02d}:00 ({rules.get('regulation')})."
        )
    else:
        outcome = "CONNECTED"
        block_reason = None
        message = f"Outbound call permitted at local hour {local_hour:02d}:00."

    conn = sqlite3.connect(str(db_path or DEFAULT_SANDBOX_DB))
    try:
        conn.execute(
            """
            INSERT INTO dialer_call_logs (agent_id, customer_id, local_hour, attempted_at, outcome, block_reason)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (agent_id, customer_id, local_hour, now_iso, outcome, block_reason),
        )
        conn.commit()
    finally:
        conn.close()

    log_file = logs_path or DEFAULT_LOGS_PATH
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_entry = {
        "timestamp": now_iso,
        "service": "dialer_service",
        "level": "WARN" if outcome == "BLOCKED" else "INFO",
        "event": block_reason or "CALL_CONNECTED",
        "agent_id": agent_id,
        "customer_id": customer_id,
        "local_hour": local_hour,
        "message": message,
    }
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(log_entry) + "\n")

    return {
        "allowed": outcome == "CONNECTED",
        "outcome": outcome,
        "code": block_reason or "OK",
        "message": message,
        "policy_window": f"{min_hour:02d}:00-{max_hour:02d}:00",
    }
