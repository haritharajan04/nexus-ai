"""Data access repositories for Nexus AI control-plane SQLite database."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nexus_ai.db.database import from_json, get_conn, new_id, to_json, utc_now_iso


def log_audit(
    action: str,
    actor_type: str = "system",
    actor_id: str | None = None,
    issue_id: str | None = None,
    details: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> str:
    """Append an immutable audit log entry."""
    audit_id = new_id()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO audit_logs (id, issue_id, actor_type, actor_id, action, details_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (audit_id, issue_id, actor_type, actor_id, action, to_json(details or {}), utc_now_iso()),
        )
    return audit_id


def list_audit_logs(issue_id: str | None = None, limit: int = 100, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Fetch recent audit logs optionally scoped by issue_id."""
    with get_conn(db_path) as conn:
        if issue_id:
            rows = conn.execute(
                "SELECT * FROM audit_logs WHERE issue_id = ? ORDER BY created_at DESC LIMIT ?",
                (issue_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["details"] = from_json(d.pop("details_json", "{}"), {})
        result.append(d)
    return result


# ==========================================
# USERS
# ==========================================

def list_users(db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM users WHERE is_active = 1 ORDER BY role, full_name").fetchall()
        return [dict(r) for r in rows]


def get_user(user_id: str, db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def get_user_by_role(role: str, db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE role = ? AND is_active = 1 LIMIT 1", (role,)).fetchone()
        return dict(row) if row else None


# ==========================================
# ISSUES & MESSAGES
# ==========================================

def _next_issue_key(conn: Any) -> str:
    row = conn.execute("SELECT COUNT(*) AS cnt FROM issues").fetchone()
    num = (row["cnt"] if row else 0) + 101
    while conn.execute("SELECT 1 FROM issues WHERE issue_key = ?", (f"NX-{num}",)).fetchone():
        num += 1
    return f"NX-{num}"


def create_issue(
    title: str,
    initial_prompt: str,
    requester_id: str,
    priority: str = "medium",
    status: str = "gathering_context",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Create an issue and persist its initial user message."""
    issue_id = new_id()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        issue_key = _next_issue_key(conn)
        conn.execute(
            """
            INSERT INTO issues (
                id, issue_key, title, initial_prompt, requester_id,
                status, current_classification, classification_confidence,
                priority, last_activity_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'unclassified', 0.0, ?, ?, ?, ?)
            """,
            (issue_id, issue_key, title, initial_prompt, requester_id, status, priority, now, now, now),
        )
        msg_id = new_id()
        requester = conn.execute("SELECT full_name, role FROM users WHERE id = ?", (requester_id,)).fetchone()
        label = f"{requester['full_name']} ({requester['role']})" if requester else "Requester"
        conn.execute(
            """
            INSERT INTO messages (id, issue_id, sender_type, sender_user_id, sender_label, content, metadata_json, created_at)
            VALUES (?, ?, 'user', ?, ?, ?, '{}', ?)
            """,
            (msg_id, issue_id, requester_id, label, initial_prompt, now),
        )
    log_audit("issue_created", actor_type="user", actor_id=requester_id, issue_id=issue_id, details={"issue_key": issue_key, "title": title}, db_path=db_path)
    return get_issue(issue_id, db_path=db_path)  # type: ignore[return-value]


def list_issues(
    status: str | None = None,
    classification: str | None = None,
    search: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    clauses = ["1=1"]
    params: list[Any] = []
    if status and status != "all":
        clauses.append("i.status = ?")
        params.append(status)
    if classification and classification != "all":
        clauses.append("i.current_classification = ?")
        params.append(classification)
    if search:
        clauses.append("(i.title LIKE ? OR i.issue_key LIKE ? OR i.initial_prompt LIKE ?)")
        like = f"%{search}%"
        params.extend([like, like, like])
    where_sql = " AND ".join(clauses)
    with get_conn(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT i.*, u.full_name AS requester_name, u.role AS requester_role
            FROM issues i
            JOIN users u ON u.id = i.requester_id
            WHERE {where_sql}
            ORDER BY i.updated_at DESC
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def get_issue(issue_id: str, db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT i.*, u.full_name AS requester_name, u.role AS requester_role
            FROM issues i
            JOIN users u ON u.id = i.requester_id
            WHERE i.id = ? OR i.issue_key = ?
            """,
            (issue_id, issue_id),
        ).fetchone()
        return dict(row) if row else None


def update_issue_fields(issue_id: str, db_path: Path | None = None, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = utc_now_iso()
    fields["last_activity_at"] = fields["updated_at"]
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [issue_id]
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE issues SET {cols} WHERE id = ?", vals)


def add_message(
    issue_id: str,
    sender_type: str,
    content: str,
    sender_user_id: str | None = None,
    sender_label: str | None = None,
    metadata: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    msg_id = new_id()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        if not sender_label and sender_user_id:
            u = conn.execute("SELECT full_name, role FROM users WHERE id = ?", (sender_user_id,)).fetchone()
            if u:
                sender_label = f"{u['full_name']} ({u['role']})"
        conn.execute(
            """
            INSERT INTO messages (id, issue_id, sender_type, sender_user_id, sender_label, content, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (msg_id, issue_id, sender_type, sender_user_id, sender_label or sender_type, content, to_json(metadata or {}), now),
        )
        conn.execute("UPDATE issues SET last_activity_at = ?, updated_at = ? WHERE id = ?", (now, now, issue_id))
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        d = dict(row)
        d["metadata"] = from_json(d.pop("metadata_json", "{}"), {})
        return d


def list_messages(issue_id: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE issue_id = ? ORDER BY created_at ASC",
            (issue_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["metadata"] = from_json(d.pop("metadata_json", "{}"), {})
            out.append(d)
        return out


# ==========================================
# CLASSIFICATIONS
# ==========================================

def record_classification(
    issue_id: str,
    new_classification: str,
    confidence: float,
    rationale: str,
    evidence: list[str] | None = None,
    changed_by: str = "ai_agent",
    actor_user_id: str | None = None,
    duplicate_of_issue_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    entry_id = new_id()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        cur = conn.execute("SELECT current_classification FROM issues WHERE id = ?", (issue_id,)).fetchone()
        prev = cur["current_classification"] if cur else None
        conn.execute(
            """
            INSERT INTO classification_history (
                id, issue_id, previous_classification, new_classification,
                confidence, rationale, evidence_json, changed_by, actor_user_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (entry_id, issue_id, prev, new_classification, float(confidence), rationale, to_json(evidence or []), changed_by, actor_user_id, now),
        )
        conn.execute(
            """
            UPDATE issues
            SET current_classification = ?, classification_confidence = ?,
                duplicate_of_issue_id = COALESCE(?, duplicate_of_issue_id),
                updated_at = ?, last_activity_at = ?
            WHERE id = ?
            """,
            (new_classification, float(confidence), duplicate_of_issue_id, now, now, issue_id),
        )
    log_audit(
        "classification_recorded",
        actor_type="ai_agent" if changed_by == "ai_agent" else "user",
        actor_id=actor_user_id,
        issue_id=issue_id,
        details={"previous": prev, "new": new_classification, "confidence": confidence, "rationale": rationale},
        db_path=db_path,
    )
    return {
        "id": entry_id,
        "previous_classification": prev,
        "new_classification": new_classification,
        "confidence": confidence,
        "rationale": rationale,
        "evidence": evidence or [],
    }


def list_classification_history(issue_id: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM classification_history WHERE issue_id = ? ORDER BY created_at ASC",
            (issue_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["evidence"] = from_json(d.pop("evidence_json", "[]"), [])
            out.append(d)
        return out


# ==========================================
# INVESTIGATIONS & PATCHES / MOCK PRS
# ==========================================

def get_or_create_investigation(issue_id: str, db_path: Path | None = None) -> dict[str, Any]:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM investigations WHERE issue_id = ? ORDER BY created_at DESC LIMIT 1",
            (issue_id,),
        ).fetchone()
        if row:
            return _hydrate_investigation(dict(row))
        inv_id = new_id()
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO investigations (id, issue_id, status, created_at, updated_at)
            VALUES (?, ?, 'running', ?, ?)
            """,
            (inv_id, issue_id, now, now),
        )
        row = conn.execute("SELECT * FROM investigations WHERE id = ?", (inv_id,)).fetchone()
        return _hydrate_investigation(dict(row))


def _hydrate_investigation(d: dict[str, Any]) -> dict[str, Any]:
    d["reproduction_steps"] = from_json(d.pop("reproduction_steps_json", "[]"), [])
    d["log_findings"] = from_json(d.pop("log_findings_json", "[]"), [])
    d["db_findings"] = from_json(d.pop("db_findings_json", "[]"), [])
    d["code_findings"] = from_json(d.pop("code_findings_json", "[]"), [])
    return d


def update_investigation(
    investigation_id: str,
    db_path: Path | None = None,
    **fields: Any,
) -> None:
    json_map = {
        "reproduction_steps": "reproduction_steps_json",
        "log_findings": "log_findings_json",
        "db_findings": "db_findings_json",
        "code_findings": "code_findings_json",
    }
    mapped: dict[str, Any] = {"updated_at": utc_now_iso()}
    for k, v in fields.items():
        if k in json_map:
            mapped[json_map[k]] = to_json(v)
        else:
            mapped[k] = v
    cols = ", ".join(f"{k} = ?" for k in mapped)
    vals = list(mapped.values()) + [investigation_id]
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE investigations SET {cols} WHERE id = ?", vals)


def list_investigations(issue_id: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        if issue_id:
            rows = conn.execute("SELECT * FROM investigations WHERE issue_id = ? ORDER BY created_at DESC", (issue_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM investigations ORDER BY created_at DESC").fetchall()
        return [_hydrate_investigation(dict(r)) for r in rows]


def create_patch_attempt(
    investigation_id: str,
    issue_id: str,
    branch_name: str,
    file_path: str,
    diff_content: str,
    hypothesis: str,
    test_command: str = "pytest",
    db_path: Path | None = None,
) -> dict[str, Any]:
    patch_id = new_id()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM patch_attempts WHERE investigation_id = ?", (investigation_id,)).fetchone()["c"]
        conn.execute(
            """
            INSERT INTO patch_attempts (
                id, investigation_id, issue_id, attempt_number, branch_name,
                file_path, diff_content, hypothesis, test_command, pr_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'none', ?)
            """,
            (patch_id, investigation_id, issue_id, cnt + 1, branch_name, file_path, diff_content, hypothesis, test_command, now),
        )
        row = conn.execute("SELECT * FROM patch_attempts WHERE id = ?", (patch_id,)).fetchone()
        return dict(row)


def update_patch_attempt(patch_id: str, db_path: Path | None = None, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [patch_id]
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE patch_attempts SET {cols} WHERE id = ?", vals)


def list_patch_attempts(issue_id: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        if issue_id:
            rows = conn.execute("SELECT * FROM patch_attempts WHERE issue_id = ? ORDER BY created_at DESC", (issue_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM patch_attempts ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]


def get_latest_patch_for_branch(issue_id: str, branch_name: str, db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM patch_attempts WHERE issue_id = ? AND branch_name = ? ORDER BY created_at DESC LIMIT 1",
            (issue_id, branch_name),
        ).fetchone()
        return dict(row) if row else None


# ==========================================
# PRDS, VERSIONS & CONFLICTS
# ==========================================

def upsert_prd_version(
    issue_id: str,
    title: str,
    sections: dict[str, Any],
    acceptance_criteria: list[str],
    success_metrics: list[str],
    agreed_decisions: list[dict[str, Any]] | None = None,
    change_summary: str = "Initial PRD version",
    authored_by: str = "ai_agent",
    status: str = "pending_approval",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Create or append a new immutable PRD version."""
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        existing = conn.execute("SELECT * FROM prds WHERE issue_id = ?", (issue_id,)).fetchone()
        if existing:
            prd_id = existing["id"]
            new_ver = int(existing["current_version"]) + 1
            conn.execute(
                "UPDATE prds SET title = ?, current_version = ?, status = ?, updated_at = ? WHERE id = ?",
                (title, new_ver, status, now, prd_id),
            )
        else:
            prd_id = new_id()
            new_ver = 1
            conn.execute(
                "INSERT INTO prds (id, issue_id, title, current_version, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (prd_id, issue_id, title, new_ver, status, now, now),
            )

        ver_id = new_id()
        conn.execute(
            """
            INSERT INTO prd_versions (
                id, prd_id, version_number, sections_json, acceptance_criteria_json,
                success_metrics_json, agreed_decisions_json, change_summary, authored_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ver_id,
                prd_id,
                new_ver,
                to_json(sections),
                to_json(acceptance_criteria),
                to_json(success_metrics),
                to_json(agreed_decisions or []),
                change_summary,
                authored_by,
                now,
            ),
        )
    log_audit("prd_version_created", actor_type="ai_agent" if authored_by == "ai_agent" else "user", issue_id=issue_id, details={"prd_id": prd_id, "version": new_ver, "summary": change_summary}, db_path=db_path)
    return get_prd_for_issue(issue_id, db_path=db_path)  # type: ignore[return-value]


def get_prd_for_issue(issue_id: str, db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        prd = conn.execute("SELECT * FROM prds WHERE issue_id = ?", (issue_id,)).fetchone()
        if not prd:
            return None
        d = dict(prd)
        versions = conn.execute(
            "SELECT * FROM prd_versions WHERE prd_id = ? ORDER BY version_number DESC",
            (d["id"],),
        ).fetchall()
        hydrated_versions = []
        for v in versions:
            vd = dict(v)
            vd["sections"] = from_json(vd.pop("sections_json", "{}"), {})
            vd["acceptance_criteria"] = from_json(vd.pop("acceptance_criteria_json", "[]"), [])
            vd["success_metrics"] = from_json(vd.pop("success_metrics_json", "[]"), [])
            vd["agreed_decisions"] = from_json(vd.pop("agreed_decisions_json", "[]"), [])
            hydrated_versions.append(vd)
        d["versions"] = hydrated_versions
        return d


def list_all_prds(db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT p.*, i.issue_key, i.title AS issue_title
            FROM prds p
            JOIN issues i ON i.id = p.issue_id
            ORDER BY p.updated_at DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def create_prd_conflict(
    prd_id: str,
    issue_id: str,
    section_key: str,
    existing_decision: str,
    conflicting_requirement: str,
    ai_analysis: str,
    existing_stakeholder: str = "Operations Lead",
    conflicting_stakeholder: str = "Compliance / Finance Lead",
    db_path: Path | None = None,
) -> dict[str, Any]:
    conflict_id = new_id()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO prd_conflicts (
                id, prd_id, issue_id, section_key, existing_decision, existing_stakeholder,
                conflicting_requirement, conflicting_stakeholder, ai_analysis, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
            """,
            (
                conflict_id,
                prd_id,
                issue_id,
                section_key,
                existing_decision,
                existing_stakeholder,
                conflicting_requirement,
                conflicting_stakeholder,
                ai_analysis,
                now,
            ),
        )
        conn.execute("UPDATE prds SET status = 'conflict_blocked', updated_at = ? WHERE id = ?", (now, prd_id))
        row = conn.execute("SELECT * FROM prd_conflicts WHERE id = ?", (conflict_id,)).fetchone()
    log_audit("prd_conflict_flagged", actor_type="ai_agent", issue_id=issue_id, details={"conflict_id": conflict_id, "section": section_key}, db_path=db_path)
    return dict(row)


def list_prd_conflicts(issue_id: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        if issue_id:
            rows = conn.execute("SELECT * FROM prd_conflicts WHERE issue_id = ? ORDER BY created_at DESC", (issue_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM prd_conflicts ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]


# ==========================================
# ENGINEERING TASKS, FOLLOWUPS & APPROVALS
# ==========================================

def _next_task_key(conn: Any) -> str:
    row = conn.execute("SELECT COUNT(*) AS cnt FROM engineering_tasks").fetchone()
    num = (row["cnt"] if row else 0) + 201
    while conn.execute("SELECT 1 FROM engineering_tasks WHERE task_key = ?", (f"ENG-{num}",)).fetchone():
        num += 1
    return f"ENG-{num}"


def create_engineering_task(
    issue_id: str,
    title: str,
    description: str,
    task_type: str = "feature_task",
    priority: str = "medium",
    prd_id: str | None = None,
    investigation_id: str | None = None,
    blockers: list[str] | None = None,
    assignee_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    task_id = new_id()
    now = utc_now_iso()
    status = "blocked" if blockers else "todo"
    with get_conn(db_path) as conn:
        task_key = _next_task_key(conn)
        conn.execute(
            """
            INSERT INTO engineering_tasks (
                id, task_key, issue_id, prd_id, investigation_id, title, description,
                task_type, priority, status, blockers_json, assignee_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (task_id, task_key, issue_id, prd_id, investigation_id, title, description, task_type, priority, status, to_json(blockers or []), assignee_id, now, now),
        )
        row = conn.execute("SELECT * FROM engineering_tasks WHERE id = ?", (task_id,)).fetchone()
    log_audit("engineering_task_created", actor_type="ai_agent", issue_id=issue_id, details={"task_key": task_key, "title": title, "status": status}, db_path=db_path)
    d = dict(row)
    d["blockers"] = from_json(d.pop("blockers_json", "[]"), [])
    return d


def list_engineering_tasks(issue_id: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        base_sql = """
            SELECT t.*, i.issue_key, u.full_name AS assignee_name
            FROM engineering_tasks t
            JOIN issues i ON i.id = t.issue_id
            LEFT JOIN users u ON u.id = t.assignee_id
        """
        if issue_id:
            rows = conn.execute(base_sql + " WHERE t.issue_id = ? ORDER BY t.created_at DESC", (issue_id,)).fetchall()
        else:
            rows = conn.execute(base_sql + " ORDER BY t.created_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["blockers"] = from_json(d.pop("blockers_json", "[]"), [])
            out.append(d)
        return out


def update_engineering_task(task_id: str, db_path: Path | None = None, **fields: Any) -> None:
    mapped: dict[str, Any] = {"updated_at": utc_now_iso()}
    for k, v in fields.items():
        if k == "blockers":
            mapped["blockers_json"] = to_json(v)
        else:
            mapped[k] = v
    cols = ", ".join(f"{k} = ?" for k in mapped)
    vals = list(mapped.values()) + [task_id]
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE engineering_tasks SET {cols} WHERE id = ?", vals)


def create_approval(
    issue_id: str,
    approval_type: str,
    target_id: str,
    required_role: str,
    summary: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    app_id = new_id()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO approvals (id, issue_id, approval_type, target_id, required_role, summary, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (app_id, issue_id, approval_type, target_id, required_role, summary, now),
        )
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (app_id,)).fetchone()
    log_audit("approval_requested", actor_type="ai_agent", issue_id=issue_id, details={"approval_id": app_id, "type": approval_type, "required_role": required_role}, db_path=db_path)
    return dict(row)


def list_approvals(status: str | None = None, issue_id: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    clauses = ["1=1"]
    params: list[Any] = []
    if status and status != "all":
        clauses.append("a.status = ?")
        params.append(status)
    if issue_id:
        clauses.append("a.issue_id = ?")
        params.append(issue_id)
    where_sql = " AND ".join(clauses)
    with get_conn(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT a.*, i.issue_key, i.title AS issue_title, u.full_name AS decided_by_name
            FROM approvals a
            JOIN issues i ON i.id = a.issue_id
            LEFT JOIN users u ON u.id = a.decided_by
            WHERE {where_sql}
            ORDER BY a.created_at DESC
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def create_followup(
    issue_id: str,
    followup_type: str,
    message: str,
    task_id: str | None = None,
    target_user_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    fid = new_id()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO ticket_followups (id, issue_id, task_id, followup_type, target_user_id, message, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'sent', ?)
            """,
            (fid, issue_id, task_id, followup_type, target_user_id, message, now),
        )
        row = conn.execute("SELECT * FROM ticket_followups WHERE id = ?", (fid,)).fetchone()
        return dict(row)


def list_followups(issue_id: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        if issue_id:
            rows = conn.execute("SELECT * FROM ticket_followups WHERE issue_id = ? ORDER BY created_at DESC", (issue_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM ticket_followups ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]


# ==========================================
# KNOWLEDGE BASE
# ==========================================

def create_knowledge_item(
    item_type: str,
    title: str,
    content: str,
    tags: list[str] | None = None,
    source_issue_id: str | None = None,
    is_active: bool = True,
    embedding: list[float] | None = None,
    created_by: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    kid = new_id()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO knowledge_items (
                id, item_type, title, content, tags_json, source_issue_id,
                is_active, embedding_json, created_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (kid, item_type, title, content, to_json(tags or []), source_issue_id, 1 if is_active else 0, to_json(embedding) if embedding else None, created_by, now, now),
        )
        row = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (kid,)).fetchone()
    d = dict(row)
    d["tags"] = from_json(d.pop("tags_json", "[]"), [])
    d["embedding"] = from_json(d.pop("embedding_json", None), None)
    d["is_active"] = bool(d["is_active"])
    return d


def list_knowledge_items(include_inactive: bool = True, item_type: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    clauses = ["1=1"]
    params: list[Any] = []
    if not include_inactive:
        clauses.append("is_active = 1")
    if item_type and item_type != "all":
        clauses.append("item_type = ?")
        params.append(item_type)
    where_sql = " AND ".join(clauses)
    with get_conn(db_path) as conn:
        rows = conn.execute(f"SELECT * FROM knowledge_items WHERE {where_sql} ORDER BY updated_at DESC", params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["tags"] = from_json(d.pop("tags_json", "[]"), [])
        d["embedding"] = from_json(d.pop("embedding_json", None), None)
        d["is_active"] = bool(d["is_active"])
        out.append(d)
    return out


def set_knowledge_active(item_id: str, is_active: bool, superseded_by: str | None = None, db_path: Path | None = None) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE knowledge_items SET is_active = ?, superseded_by = ?, updated_at = ? WHERE id = ?",
            (1 if is_active else 0, superseded_by, utc_now_iso(), item_id),
        )


# ==========================================
# AGENT RUNS, TOOL CALLS & EVAL RUNS
# ==========================================

def create_agent_run(
    issue_id: str,
    model_used: str,
    trigger_message_id: str | None = None,
    db_path: Path | None = None,
) -> str:
    run_id = new_id()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO agent_runs (id, issue_id, trigger_message_id, model_used, status, created_at)
            VALUES (?, ?, ?, ?, 'running', ?)
            """,
            (run_id, issue_id, trigger_message_id, model_used, utc_now_iso()),
        )
    return run_id


def complete_agent_run(
    run_id: str,
    status: str,
    iterations: int,
    prompt_tokens: int,
    completion_tokens: int,
    estimated_cost_usd: float,
    latency_ms: int,
    error_message: str | None = None,
    db_path: Path | None = None,
) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE agent_runs
            SET status = ?, iterations = ?, prompt_tokens = ?, completion_tokens = ?,
                estimated_cost_usd = ?, latency_ms = ?, error_message = ?, completed_at = ?
            WHERE id = ?
            """,
            (status, iterations, prompt_tokens, completion_tokens, estimated_cost_usd, latency_ms, error_message, utc_now_iso(), run_id),
        )


def record_tool_call(
    agent_run_id: str,
    step_index: int,
    tool_name: str,
    arguments: dict[str, Any],
    result_summary: Any,
    status: str,
    duration_ms: int,
    db_path: Path | None = None,
) -> str:
    tc_id = new_id()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO tool_calls (id, agent_run_id, step_index, tool_name, arguments_json, result_summary_json, status, duration_ms, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (tc_id, agent_run_id, step_index, tool_name, to_json(arguments), to_json(result_summary), status, duration_ms, utc_now_iso()),
        )
    return tc_id


def list_agent_runs_with_tools(issue_id: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        if issue_id:
            runs = conn.execute("SELECT * FROM agent_runs WHERE issue_id = ? ORDER BY created_at DESC", (issue_id,)).fetchall()
        else:
            runs = conn.execute("SELECT * FROM agent_runs ORDER BY created_at DESC LIMIT 50").fetchall()
        out = []
        for r in runs:
            rd = dict(r)
            tcs = conn.execute("SELECT * FROM tool_calls WHERE agent_run_id = ? ORDER BY step_index ASC", (rd["id"],)).fetchall()
            parsed_tcs = []
            for tc in tcs:
                tcd = dict(tc)
                tcd["arguments"] = from_json(tcd.pop("arguments_json", "{}"), {})
                tcd["result_summary"] = from_json(tcd.pop("result_summary_json", "{}"), {})
                parsed_tcs.append(tcd)
            rd["tool_calls"] = parsed_tcs
            out.append(rd)
        return out


def save_eval_run(
    run_label: str,
    model_name: str,
    total_cases: int,
    passed_cases: int,
    avg_judge_score: float,
    total_cost_usd: float,
    avg_latency_ms: int,
    results: list[dict[str, Any]],
    db_path: Path | None = None,
) -> dict[str, Any]:
    eid = new_id()
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO eval_runs (
                id, run_label, model_name, total_cases, passed_cases,
                avg_judge_score, total_cost_usd, avg_latency_ms, results_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (eid, run_label, model_name, total_cases, passed_cases, avg_judge_score, total_cost_usd, avg_latency_ms, to_json(results), now),
        )
        row = conn.execute("SELECT * FROM eval_runs WHERE id = ?", (eid,)).fetchone()
    d = dict(row)
    d["results"] = from_json(d.pop("results_json", "[]"), [])
    return d


def list_eval_runs(db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM eval_runs ORDER BY created_at DESC LIMIT 20").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["results"] = from_json(d.pop("results_json", "[]"), [])
        out.append(d)
    return out


def get_overview_metrics(db_path: Path | None = None) -> dict[str, Any]:
    """Compute enterprise overview KPIs directly from SQLite."""
    with get_conn(db_path) as conn:
        total_issues = conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0]
        resolved_auto = conn.execute(
            "SELECT COUNT(*) FROM issues WHERE status IN ('resolved_autonomously', 'pending_validation', 'closed')"
        ).fetchone()[0]
        escalated = conn.execute("SELECT COUNT(*) FROM issues WHERE status = 'escalated'").fetchone()[0]
        pending_approvals = conn.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending'").fetchone()[0]
        open_tasks = conn.execute("SELECT COUNT(*) FROM engineering_tasks WHERE status != 'done'").fetchone()[0]
        open_conflicts = conn.execute("SELECT COUNT(*) FROM prd_conflicts WHERE status = 'open'").fetchone()[0]
        run_stats = conn.execute(
            "SELECT COUNT(*) AS runs, COALESCE(SUM(estimated_cost_usd), 0.0) AS cost, COALESCE(AVG(latency_ms), 0) AS avg_ms FROM agent_runs"
        ).fetchone()
    return {
        "total_issues": total_issues,
        "resolved_or_validated": resolved_auto,
        "escalated": escalated,
        "pending_approvals": pending_approvals,
        "open_tasks": open_tasks,
        "open_conflicts": open_conflicts,
        "total_agent_runs": run_stats["runs"],
        "total_cost_usd": round(float(run_stats["cost"]), 4),
        "avg_latency_ms": int(run_stats["avg_ms"]),
    }
