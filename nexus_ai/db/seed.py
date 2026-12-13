"""Initializes SQLite DB with RBAC users, org knowledge rules, historical PRDs, and bugs."""

from __future__ import annotations

from pathlib import Path

from nexus_ai.db.database import get_conn, init_db, utc_now_iso
from nexus_ai.db.repositories import create_knowledge_item, log_audit
from sandbox_app.seed_sandbox import ensure_sandbox_initialized


SEED_USERS = [
    {
        "id": "usr-requester-01",
        "email": "priya.sharma@finpulse.internal",
        "full_name": "Priya Sharma",
        "role": "requester",
        "department": "Collections Operations",
    },
    {
        "id": "usr-pm-01",
        "email": "arjun.kapoor@finpulse.internal",
        "full_name": "Arjun Kapoor",
        "role": "pm",
        "department": "Product Management",
    },
    {
        "id": "usr-eng-01",
        "email": "rohan.verma@finpulse.internal",
        "full_name": "Rohan Verma",
        "role": "engineer",
        "department": "Platform Engineering",
    },
    {
        "id": "usr-admin-01",
        "email": "kavya.nair@finpulse.internal",
        "full_name": "Kavya Nair",
        "role": "admin",
        "department": "Compliance & Risk",
    },
]

SEED_KNOWLEDGE = [
    {
        "item_type": "business_rule",
        "title": "RBI / TRAI Calling Hours Compliance Policy (08:00 AM - 07:00 PM)",
        "content": (
            "MANDATORY COMPLIANCE RULE: Under RBI and TRAI Collections Fair Practice Guidelines, "
            "outbound collection calls are strictly prohibited after 7:00 PM (19:00) and before 8:00 AM (08:00) "
            "in the customer's local time. FinPulse Ops dialer enforces this in sandbox_app/config/compliance_rules.json "
            "by returning CALL_BLOCKED_COMPLIANCE_WINDOW. Do NOT disable this restriction."
        ),
        "tags": ["compliance", "dialer", "7pm", "19:00", "rbi", "trai", "calling_window"],
        "is_active": True,
    },
    {
        "item_type": "business_rule",
        "title": "PII Masking Policy for Customer Collection CSV Exports",
        "content": (
            "DATA PRIVACY POLICY: Any exported customer collection report (CSV or Excel) MUST mask customer phone "
            "numbers (last 4 digits visible only) and MUST exclude personal_email addresses unless an Admin-approved "
            "regulatory audit exception is recorded."
        ),
        "tags": ["pii", "csv", "export", "compliance", "masking", "phone", "email"],
        "is_active": True,
    },
    {
        "item_type": "business_rule",
        "title": "Contractual SLA for VIP & Enterprise Late Fee Waivers",
        "content": (
            "BILLING POLICY: Late fees are 5% of unpaid principal (principal_due - partial_paid) ONLY after "
            "grace_period_days has elapsed. VIP accounts are capped at $250 / INR 250. ENTERPRISE accounts receive "
            "a 50% contractual SLA discount. Any fix modifying late fee logic MUST preserve all three rules."
        ),
        "tags": ["late_fee", "billing", "partial_payment", "grace_period", "vip", "enterprise"],
        "is_active": True,
    },
    {
        "item_type": "product_doc",
        "title": "FinPulse Dialer v2 & CRM Wrap-Up Architecture",
        "content": (
            "Dialer v2 handles outbound queue routing, compliance window checks, and call disposition logging. "
            "Agents currently spend ~4 minutes post-call manually writing wrap-up notes and opening 3 separate "
            "screens to inspect recent payment history. Structured disposition templates exist, but automated "
            "transcript summarization and inline payment timeline panels are not yet built."
        ),
        "tags": ["dialer", "agent_productivity", "wrap_up", "crm", "aht"],
        "is_active": True,
    },
    {
        "item_type": "resolved_bug",
        "title": "Resolved Bug NX-088: Settlement Mismatch in North Zone Reversed ACH",
        "content": (
            "Previous incident where REVERSED ACH payouts were counted in North Zone dashboard totals. "
            "Fixed by restricting aggregation queries to status = 'PAID' and excluding REVERSED/REFUNDED statuses."
        ),
        "tags": ["dashboard", "collections", "rollup", "reversed", "refunded", "settlement"],
        "is_active": True,
    },
    {
        "item_type": "historical_prd",
        "title": "Historical PRD: Automated WhatsApp Payment Reminder Queue (v1)",
        "content": (
            "Implemented WhatsApp payment reminder dispatch with permanent failure detection for INVALID_NUMBER "
            "and OPTED_OUT error codes so dead numbers do not exhaust retry budgets."
        ),
        "tags": ["whatsapp", "notifications", "prd", "retry"],
        "is_active": True,
    },
    {
        "item_type": "product_doc",
        "title": "[OUTDATED 2024] Legacy Dialer Calling Window 07:00 AM - 09:00 PM",
        "content": (
            "DEPRECATED DOC: In 2024, FinPulse permitted calls until 9:00 PM (21:00). "
            "Superseded by RBI/TRAI 7:00 PM (19:00) cutoff policy."
        ),
        "tags": ["dialer", "calling_window", "deprecated", "9pm"],
        "is_active": False,
    },
    {
        "item_type": "ai_correction",
        "title": "AI Correction: Never Treat Intentional Compliance Blocks as Code Bugs",
        "content": (
            "Past AI mistake: Agent classified a 7 PM dialer block complaint as a bug and attempted to edit "
            "compliance_rules.json. Correction: Always inspect compliance_rules.json and business_rule KB entries "
            "before classifying; reclassify to config_or_ops when policy enforcement is intentional."
        ),
        "tags": ["ai_correction", "compliance", "classification", "7pm"],
        "is_active": True,
    },
]


def seed_all(db_path: Path | None = None) -> None:
    """Ensure DB schema, sandbox, RBAC users, and knowledge base are seeded."""
    path = init_db(db_path)
    ensure_sandbox_initialized()
    now = utc_now_iso()

    with get_conn(path) as conn:
        for u in SEED_USERS:
            conn.execute(
                """
                INSERT OR IGNORE INTO users (id, email, full_name, role, department, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (u["id"], u["email"], u["full_name"], u["role"], u["department"], now),
            )
        kb_count = conn.execute("SELECT COUNT(*) FROM knowledge_items").fetchone()[0]

    if kb_count == 0:
        for item in SEED_KNOWLEDGE:
            create_knowledge_item(
                item_type=item["item_type"],
                title=item["title"],
                content=item["content"],
                tags=item["tags"],
                is_active=item["is_active"],
                created_by="usr-admin-01",
                db_path=path,
            )
        log_audit("system_seeded", actor_type="system", details={"users": len(SEED_USERS), "knowledge": len(SEED_KNOWLEDGE)}, db_path=path)


if __name__ == "__main__":
    seed_all()
    print("Nexus AI database and FinPulse Ops sandbox initialized.")
