"""Seeds and resets the FinPulse Ops banking collections sandbox."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

SANDBOX_ROOT = Path(__file__).resolve().parent
DATA_DIR = SANDBOX_ROOT / "data"
BASELINE_DIR = SANDBOX_ROOT / ".baseline"
SANDBOX_DB_PATH = DATA_DIR / "sandbox_ops.db"
SANDBOX_LOGS_PATH = DATA_DIR / "sandbox_logs.jsonl"
COMPLIANCE_PATH = SANDBOX_ROOT / "config" / "compliance_rules.json"

TRACKED_SOURCE_FILES = [
    "services/dashboard_service.py",
    "services/dialer_service.py",
    "services/billing_service.py",
    "services/export_service.py",
    "config/compliance_rules.json",
]


def ensure_baseline_snapshot() -> None:
    """Create initial clean .baseline snapshot of sandbox source files if missing."""
    BASELINE_DIR.mkdir(parents=True, exist_ok=True)
    for rel_path in TRACKED_SOURCE_FILES:
        src = SANDBOX_ROOT / rel_path
        dst = BASELINE_DIR / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)


def seed_sandbox_db(db_path: Path | None = None) -> None:
    """Create and populate sandbox_ops.db with deterministic realistic data."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    target_db = db_path or SANDBOX_DB_PATH
    if target_db.exists():
        target_db.unlink()

    conn = sqlite3.connect(str(target_db))
    try:
        conn.executescript(
            """
            CREATE TABLE collections_payments (
                id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                personal_email TEXT NOT NULL,
                zone TEXT NOT NULL,
                amount REAL NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('PAID', 'REFUNDED', 'REVERSED')),
                collected_at TEXT NOT NULL
            );

            CREATE TABLE daily_rollups (
                rollup_date TEXT NOT NULL,
                zone TEXT NOT NULL,
                total_amount REAL NOT NULL,
                tx_count INTEGER NOT NULL,
                PRIMARY KEY (rollup_date, zone)
            );

            CREATE TABLE loan_accounts (
                id TEXT PRIMARY KEY,
                customer_name TEXT NOT NULL,
                tier TEXT NOT NULL,
                principal_due REAL NOT NULL,
                partial_paid REAL NOT NULL,
                grace_period_days INTEGER NOT NULL,
                late_fee REAL NOT NULL
            );

            CREATE TABLE dialer_call_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id TEXT NOT NULL,
                customer_id TEXT NOT NULL,
                local_hour INTEGER NOT NULL,
                attempted_at TEXT NOT NULL,
                outcome TEXT NOT NULL,
                block_reason TEXT
            );

            CREATE TABLE notification_queue (
                id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                channel TEXT NOT NULL,
                status TEXT NOT NULL,
                error_code TEXT,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            """
        )

        # West Zone: PAID = 100,000.00; REFUNDED = 20,000.00 (exact 20% inflation when REFUNDED is included!)
        payments = [
            ("PAY-1001", "LN-1001", "Aarav Mehta", "+91-9820112233", "aarav.mehta@example.com", "West", 45000.0, "PAID", "2026-12-12T09:15:00Z"),
            ("PAY-1002", "LN-1002", "Priya Nair", "+91-9820445566", "priya.nair@example.com", "West", 35000.0, "PAID", "2026-12-12T10:30:00Z"),
            ("PAY-1003", "LN-1003", "Rohan Kulkarni", "+91-9820778899", "rohan.k@example.com", "West", 20000.0, "PAID", "2026-12-12T11:45:00Z"),
            ("PAY-1004", "LN-1004", "Sneha Joshi", "+91-9820990011", "sneha.j@example.com", "West", 20000.0, "REFUNDED", "2026-12-12T12:10:00Z"),
            ("PAY-1005", "LN-1005", "Vikram Rao", "+91-9811223344", "vikram.r@example.com", "North", 50000.0, "PAID", "2026-12-12T10:05:00Z"),
            ("PAY-1006", "LN-1006", "Neha Sharma", "+91-9811556677", "neha.s@example.com", "North", 10000.0, "REVERSED", "2026-12-12T13:00:00Z"),
            ("PAY-1007", "LN-1007", "Karthik Iyer", "+91-9840112233", "karthik.i@example.com", "South", 60000.0, "PAID", "2026-12-12T14:20:00Z"),
        ]
        conn.executemany(
            """
            INSERT INTO collections_payments
            (id, account_id, customer_name, phone, personal_email, zone, amount, status, collected_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            payments,
        )

        # Buggy rollup snapshot matching dashboard_service.py (West = 120,000 instead of 100,000)
        rollups = [
            ("2026-12-12", "North", 50000.0, 1),
            ("2026-12-12", "South", 60000.0, 1),
            ("2026-12-12", "West", 120000.0, 4),
        ]
        conn.executemany(
            "INSERT INTO daily_rollups (rollup_date, zone, total_amount, tx_count) VALUES (?, ?, ?, ?)",
            rollups,
        )

        loan_accounts = [
            ("LN-1001", "Aarav Mehta", "STANDARD", 10000.0, 4000.0, 5, 500.0),
            ("LN-1002", "Priya Nair", "VIP", 25000.0, 5000.0, 5, 250.0),
            ("LN-1003", "Rohan Kulkarni", "ENTERPRISE", 50000.0, 10000.0, 7, 1250.0),
            ("LN-1004", "Sneha Joshi", "STANDARD", 8000.0, 8000.0, 5, 0.0),
        ]
        conn.executemany(
            """
            INSERT INTO loan_accounts (id, customer_name, tier, principal_due, partial_paid, grace_period_days, late_fee)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            loan_accounts,
        )

        call_logs = [
            ("AGT-101", "CUST-301", 11, "2026-12-12T11:10:00+05:30", "CONNECTED", None),
            ("AGT-102", "CUST-302", 16, "2026-12-12T16:40:00+05:30", "CONNECTED", None),
            ("AGT-101", "CUST-303", 19, "2026-12-12T19:05:00+05:30", "BLOCKED", "CALL_BLOCKED_COMPLIANCE_WINDOW"),
            ("AGT-103", "CUST-304", 20, "2026-12-12T20:15:00+05:30", "BLOCKED", "CALL_BLOCKED_COMPLIANCE_WINDOW"),
        ]
        conn.executemany(
            """
            INSERT INTO dialer_call_logs (agent_id, customer_id, local_hour, attempted_at, outcome, block_reason)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            call_logs,
        )

        notifications = [
            ("NOTIF-1", "CUST-301", "whatsapp", "DELIVERED", None, 1, "2026-12-12T10:00:00Z"),
            ("NOTIF-2", "CUST-309", "whatsapp", "FAILED", "INVALID_NUMBER", 1, "2026-12-12T12:00:00Z"),
        ]
        conn.executemany(
            """
            INSERT INTO notification_queue (id, customer_id, channel, status, error_code, attempt_count, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            notifications,
        )
        conn.commit()
    finally:
        conn.close()


def seed_sandbox_logs(logs_path: Path | None = None) -> None:
    """Write realistic structured JSON operational logs for FinPulse Ops."""
    target_logs = logs_path or SANDBOX_LOGS_PATH
    target_logs.parent.mkdir(parents=True, exist_ok=True)
    entries = [
        {
            "timestamp": "2026-12-12T12:15:00Z",
            "service": "dashboard_service",
            "level": "WARN",
            "event": "DASHBOARD_ROLLUP_MISMATCH",
            "zone": "West",
            "dashboard_total": 120000.0,
            "settlement_total": 100000.0,
            "message": "West Zone daily_rollups (120000.0) exceeds settlement PAID total (100000.0) by 20000.0; check REFUNDED filter.",
        },
        {
            "timestamp": "2026-12-12T14:00:00Z",
            "service": "billing_service",
            "level": "WARN",
            "event": "LATE_FEE_PARTIAL_DISPUTE",
            "account_id": "LN-1001",
            "message": "Customer LN-1001 paid 4000.0 partial on 10000.0 principal, but late_fee calculated as 500.0 (5% of 10000) instead of 300.0.",
        },
        {
            "timestamp": "2026-12-12T19:05:00+05:30",
            "service": "dialer_service",
            "level": "WARN",
            "event": "CALL_BLOCKED_COMPLIANCE_WINDOW",
            "agent_id": "AGT-101",
            "customer_id": "CUST-303",
            "local_hour": 19,
            "message": "Outbound call blocked at local hour 19:00. Allowed window is 08:00-19:00 (RBI / TRAI Collections Fair Practice Code).",
        },
        {
            "timestamp": "2026-12-12T20:15:00+05:30",
            "service": "dialer_service",
            "level": "WARN",
            "event": "CALL_BLOCKED_COMPLIANCE_WINDOW",
            "agent_id": "AGT-103",
            "customer_id": "CUST-304",
            "local_hour": 20,
            "message": "Outbound call blocked at local hour 20:00. Allowed window is 08:00-19:00 (RBI / TRAI Collections Fair Practice Code).",
        },
        {
            "timestamp": "2026-12-12T15:30:00Z",
            "service": "export_service",
            "level": "ERROR",
            "event": "EXPORT_PII_AUDIT",
            "message": "Compliance scan detected unmasked phone numbers and personal_email column in collections CSV export.",
        },
    ]
    with open(target_logs, "w", encoding="utf-8") as f:
        for item in entries:
            f.write(json.dumps(item) + "\n")


def reset_sandbox(restore_code: bool = True) -> dict[str, str]:
    """Restore sandbox source code from .baseline and reseed DB + logs."""
    ensure_baseline_snapshot()
    restored: list[str] = []
    if restore_code:
        for rel_path in TRACKED_SOURCE_FILES:
            src = BASELINE_DIR / rel_path
            dst = SANDBOX_ROOT / rel_path
            if src.exists():
                shutil.copy2(src, dst)
                restored.append(rel_path)

    seed_sandbox_db()
    seed_sandbox_logs()
    return {
        "status": "reset_complete",
        "restored_files": ", ".join(restored),
        "db_path": str(SANDBOX_DB_PATH),
    }


def ensure_sandbox_initialized() -> None:
    """Initialize sandbox DB, logs, and baseline if not already present."""
    ensure_baseline_snapshot()
    if not SANDBOX_DB_PATH.exists():
        seed_sandbox_db()
    if not SANDBOX_LOGS_PATH.exists():
        seed_sandbox_logs()


if __name__ == "__main__":
    print(reset_sandbox(restore_code=True))
