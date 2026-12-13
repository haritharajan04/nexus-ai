"""Human-in-the-Loop approvals, PRD editing, conflict resolution, validation & follow-ups."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nexus_ai.db import repositories as repo
from nexus_ai.db.database import get_conn, utc_now_iso


class RBACPermissionError(PermissionError):
    """Raised when a user lacks the required role for an approval or governance action."""


def decide_approval(
    approval_id: str,
    decision: str,
    decider_user: dict[str, Any],
    notes: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Approve or reject a pending HITL approval gate with strict RBAC enforcement."""
    if decision not in ("approved", "rejected"):
        raise ValueError("Decision must be 'approved' or 'rejected'.")

    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if not row:
            raise ValueError(f"Approval {approval_id} not found.")
        approval = dict(row)

    required_role = approval["required_role"]
    user_role = decider_user["role"]
    if user_role != required_role and user_role != "admin":
        raise RBACPermissionError(
            f"Role '{user_role}' cannot decide '{approval['approval_type']}'. Required role: '{required_role}' or 'admin'."
        )

    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE approvals
            SET status = ?, decided_by = ?, decision_notes = ?, decided_at = ?
            WHERE id = ?
            """,
            (decision, decider_user["id"], notes, now, approval_id),
        )

    issue_id = approval["issue_id"]
    app_type = approval["approval_type"]
    target_id = approval["target_id"]

    if app_type == "merge_pr":
        if decision == "approved":
            repo.update_patch_attempt(target_id, db_path=db_path, pr_status="approved")
            repo.update_issue_fields(issue_id, db_path=db_path, status="pending_validation")
            repo.create_followup(
                issue_id=issue_id,
                followup_type="post_delivery_check",
                message=f"PR approved by {decider_user['full_name']} (staging/sandbox). Please validate fix.",
                db_path=db_path,
            )
        else:
            repo.update_patch_attempt(target_id, db_path=db_path, pr_status="rejected")
            repo.update_issue_fields(issue_id, db_path=db_path, status="investigating")
            if notes.strip():
                repo.create_knowledge_item(
                    item_type="ai_correction",
                    title=f"PR Rejection Feedback ({now[:10]})",
                    content=notes,
                    tags=["pr_rejected", "ai_correction"],
                    source_issue_id=issue_id,
                    created_by=decider_user["id"],
                    db_path=db_path,
                )

    elif app_type == "signoff_prd":
        prd = repo.get_prd_for_issue(issue_id, db_path=db_path)
        if prd:
            new_prd_status = "approved" if decision == "approved" else "draft"
            with get_conn(db_path) as conn:
                conn.execute("UPDATE prds SET status = ?, updated_at = ? WHERE id = ?", (new_prd_status, now, prd["id"]))
        if decision == "approved":
            repo.update_issue_fields(issue_id, db_path=db_path, status="in_progress")
            existing_tasks = repo.list_engineering_tasks(issue_id, db_path=db_path)
            if not existing_tasks and prd:
                repo.create_engineering_task(
                    issue_id=issue_id,
                    title=f"Implement PRD: {prd['title']}",
                    description=f"Approved PRD v{prd['current_version']} by {decider_user['full_name']}. Notes: {notes}",
                    task_type="feature_task",
                    priority="high",
                    prd_id=prd["id"],
                    db_path=db_path,
                )
        else:
            repo.update_issue_fields(issue_id, db_path=db_path, status="gathering_context")
            if notes.strip():
                repo.create_knowledge_item(
                    item_type="ai_correction",
                    title=f"PRD Sign-off Feedback ({now[:10]})",
                    content=notes,
                    tags=["prd_feedback", "ai_correction"],
                    source_issue_id=issue_id,
                    created_by=decider_user["id"],
                    db_path=db_path,
                )

    elif app_type == "resolve_conflict" and decision == "approved":
        resolve_prd_conflict(
            conflict_id=target_id,
            resolver_user=decider_user,
            resolution_choice=notes or "Adopted compliance-safe merged requirement",
            db_path=db_path,
        )

    repo.add_message(
        issue_id=issue_id,
        sender_type="system",
        sender_label="Governance Gate",
        content=f"Approval '{app_type}' was {decision.upper()} by {decider_user['full_name']} ({user_role}). Notes: {notes or 'None'}",
        db_path=db_path,
    )
    repo.log_audit(
        f"approval_{decision}",
        actor_type="user",
        actor_id=decider_user["id"],
        issue_id=issue_id,
        details={"approval_id": approval_id, "type": app_type, "notes": notes},
        db_path=db_path,
    )
    return {"approval_id": approval_id, "status": decision, "issue_id": issue_id}


def resolve_prd_conflict(
    conflict_id: str,
    resolver_user: dict[str, Any],
    resolution_choice: str,
    updated_edge_cases: str | None = None,
    updated_acceptance_criteria: list[str] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Resolve an open PRD stakeholder conflict and publish a new PRD version preserving provenance."""
    if resolver_user["role"] not in ("pm", "admin"):
        raise RBACPermissionError("Only 'pm' or 'admin' can resolve PRD conflicts.")

    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM prd_conflicts WHERE id = ?", (conflict_id,)).fetchone()
        if not row:
            raise ValueError(f"Conflict {conflict_id} not found.")
        conflict = dict(row)

    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE prd_conflicts
            SET status = 'resolved', resolution_choice = ?, resolved_by = ?, resolved_at = ?
            WHERE id = ?
            """,
            (resolution_choice, resolver_user["id"], now, conflict_id),
        )
        # Close any linked pending resolve_conflict approvals
        conn.execute(
            """
            UPDATE approvals
            SET status = 'approved', decided_by = ?, decision_notes = ?, decided_at = ?
            WHERE target_id = ? AND approval_type = 'resolve_conflict' AND status = 'pending'
            """,
            (resolver_user["id"], resolution_choice, now, conflict_id),
        )

    prd = repo.get_prd_for_issue(conflict["issue_id"], db_path=db_path)
    if prd and prd["versions"]:
        latest = prd["versions"][0]
        sections = dict(latest["sections"])
        sections["edge_cases"] = updated_edge_cases or (
            f"{sections.get('edge_cases', '')}\n\n[Conflict Resolved by {resolver_user['full_name']}]: {resolution_choice}".strip()
        )
        ac = updated_acceptance_criteria or (
            list(latest["acceptance_criteria"]) + [f"Conflict resolution enforced: {resolution_choice}"]
        )
        decisions = list(latest["agreed_decisions"]) + [
            {"stakeholder": resolver_user["full_name"], "decision": resolution_choice}
        ]
        repo.upsert_prd_version(
            issue_id=conflict["issue_id"],
            title=prd["title"],
            sections=sections,
            acceptance_criteria=ac,
            success_metrics=list(latest["success_metrics"]),
            agreed_decisions=decisions,
            change_summary=f"Resolved stakeholder conflict in '{conflict['section_key']}': {resolution_choice[:80]}",
            authored_by=f"human:{resolver_user['role']}",
            status="approved",
            db_path=db_path,
        )
        repo.update_issue_fields(conflict["issue_id"], db_path=db_path, status="in_progress")

    repo.log_audit(
        "prd_conflict_resolved",
        actor_type="user",
        actor_id=resolver_user["id"],
        issue_id=conflict["issue_id"],
        details={"conflict_id": conflict_id, "resolution": resolution_choice},
        db_path=db_path,
    )
    return {"conflict_id": conflict_id, "status": "resolved"}


def save_human_prd_edit(
    issue_id: str,
    editor_user: dict[str, Any],
    title: str,
    sections: dict[str, Any],
    acceptance_criteria: list[str],
    success_metrics: list[str],
    change_summary: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Save an editable PRD update from the UI as a new immutable version."""
    prd = repo.get_prd_for_issue(issue_id, db_path=db_path)
    agreed = list(prd["versions"][0]["agreed_decisions"]) if prd and prd.get("versions") else []
    status = "conflict_blocked" if any(c["status"] == "open" for c in repo.list_prd_conflicts(issue_id, db_path=db_path)) else "pending_approval"
    return repo.upsert_prd_version(
        issue_id=issue_id,
        title=title,
        sections=sections,
        acceptance_criteria=acceptance_criteria,
        success_metrics=success_metrics,
        agreed_decisions=agreed,
        change_summary=change_summary or f"Edited in PRD Studio by {editor_user['full_name']}",
        authored_by=f"human:{editor_user['role']}",
        status=status,
        db_path=db_path,
    )


def validate_issue_resolution(
    issue_id: str,
    user: dict[str, Any],
    confirmed_fixed: bool,
    notes: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Requester validates delivered fix against the original problem or reopens it."""
    issue = repo.get_issue(issue_id, db_path=db_path)
    if not issue:
        raise ValueError(f"Issue {issue_id} not found.")

    if confirmed_fixed:
        repo.update_issue_fields(issue_id, db_path=db_path, status="closed")
        repo.add_message(
            issue_id=issue_id,
            sender_type="system",
            sender_label="Resolution Validated",
            content=f"Requester {user['full_name']} confirmed the fix resolves the original issue. Notes: {notes or 'Verified.'}",
            db_path=db_path,
        )
        repo.log_audit("issue_validated_closed", actor_type="user", actor_id=user["id"], issue_id=issue_id, details={"notes": notes}, db_path=db_path)
        return {"status": "closed"}

    new_reopen_count = int(issue.get("reopen_count", 0)) + 1
    repo.update_issue_fields(issue_id, db_path=db_path, status="reopened", reopen_count=new_reopen_count)
    repo.add_message(
        issue_id=issue_id,
        sender_type="user",
        sender_user_id=user["id"],
        content=f"[REOPENED #{new_reopen_count}] Fix validation failed: {notes or 'Problem still reproduces.'}",
        db_path=db_path,
    )
    repo.log_audit("issue_reopened", actor_type="user", actor_id=user["id"], issue_id=issue_id, details={"reopen_count": new_reopen_count, "notes": notes}, db_path=db_path)
    return {"status": "reopened", "reopen_count": new_reopen_count}


def run_followup_sweep(db_path: Path | None = None) -> list[dict[str, Any]]:
    """Scan pending approvals, blocked tasks, and pending_validation issues and record followups."""
    created: list[dict[str, Any]] = []
    existing = repo.list_followups(db_path=db_path)
    existing_keys = {(f["issue_id"], f["followup_type"], f["message"][:40]) for f in existing}

    for app in repo.list_approvals(status="pending", db_path=db_path):
        msg = f"Pending {app['required_role'].upper()} approval for {app['issue_key']}: {app['summary']}"
        if (app["issue_id"], "pending_approval", msg[:40]) not in existing_keys:
            created.append(repo.create_followup(app["issue_id"], "pending_approval", msg, db_path=db_path))

    for task in repo.list_engineering_tasks(db_path=db_path):
        if task["status"] == "blocked":
            msg = f"Task {task['task_key']} is blocked: {', '.join(task.get('blockers', []))}"
            if (task["issue_id"], "blocker_nudge", msg[:40]) not in existing_keys:
                created.append(repo.create_followup(task["issue_id"], "blocker_nudge", msg, task_id=task["id"], db_path=db_path))

    for issue in repo.list_issues(status="pending_validation", db_path=db_path):
        msg = f"Awaiting requester validation on {issue['issue_key']} ({issue['title']})."
        if (issue["id"], "post_delivery_check", msg[:40]) not in existing_keys:
            created.append(repo.create_followup(issue["id"], "post_delivery_check", msg, target_user_id=issue["requester_id"], db_path=db_path))

    return created


def update_task_and_sync_issue(
    task_id: str,
    new_status: str,
    actor_user: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update task status; when all tasks for an issue are done, move issue to pending_validation."""
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM engineering_tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise ValueError(f"Task {task_id} not found.")
        task = dict(row)

    repo.update_engineering_task(task_id, db_path=db_path, status=new_status)
    repo.log_audit(
        "task_status_updated",
        actor_type="user",
        actor_id=actor_user["id"],
        issue_id=task["issue_id"],
        details={"task_key": task["task_key"], "status": new_status},
        db_path=db_path,
    )

    issue_transitioned = False
    if new_status == "done":
        sibling_tasks = repo.list_engineering_tasks(task["issue_id"], db_path=db_path)
        if sibling_tasks and all(t["status"] == "done" for t in sibling_tasks):
            repo.update_issue_fields(task["issue_id"], db_path=db_path, status="pending_validation")
            repo.create_followup(
                issue_id=task["issue_id"],
                task_id=task_id,
                followup_type="post_delivery_check",
                message=f"All engineering tasks completed ({task['task_key']} done). Awaiting requester validation.",
                db_path=db_path,
            )
            repo.add_message(
                issue_id=task["issue_id"],
                sender_type="system",
                sender_label="Delivery Tracker",
                content=f"All engineering tasks are now DONE ({task['task_key']}). Issue moved to `pending_validation` for requester confirmation.",
                db_path=db_path,
            )
            issue_transitioned = True

    return {"task_key": task["task_key"], "status": new_status, "issue_moved_to_pending_validation": issue_transitioned}
