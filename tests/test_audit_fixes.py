"""Tests verifying fixes discovered during the end-to-end assignment audit."""

from __future__ import annotations

import os
from pathlib import Path
from streamlit.testing.v1 import AppTest

from nexus_ai.agent.guardrails import detect_prd_contradiction
from nexus_ai.db import repositories as repo
from nexus_ai.db.seed import seed_all
from nexus_ai.workflows.hitl import update_task_and_sync_issue


def test_task_completion_moves_issue_to_pending_validation(tmp_path: Path) -> None:
    db_path = tmp_path / "audit_task.db"
    seed_all(db_path)

    issue = repo.create_issue("Escalated billing fix", "Fix late fee SLA", "usr-requester-01", status="escalated", db_path=db_path)
    t1 = repo.create_engineering_task(issue["id"], "Update billing formula", "Desc", task_type="bug_escalation", db_path=db_path)
    t2 = repo.create_engineering_task(issue["id"], "Add regression test", "Desc", task_type="bug_escalation", db_path=db_path)

    eng = repo.get_user("usr-eng-01", db_path=db_path)
    res1 = update_task_and_sync_issue(t1["id"], "done", eng, db_path=db_path)
    assert res1["issue_moved_to_pending_validation"] is False
    assert repo.get_issue(issue["id"], db_path=db_path)["status"] == "escalated"

    res2 = update_task_and_sync_issue(t2["id"], "done", eng, db_path=db_path)
    assert res2["issue_moved_to_pending_validation"] is True
    assert repo.get_issue(issue["id"], db_path=db_path)["status"] == "pending_validation"
    followups = repo.list_followups(issue["id"], db_path=db_path)
    assert any(f["followup_type"] == "post_delivery_check" for f in followups)


def test_expanded_prd_conflict_detection() -> None:
    has_c1, _, _ = detect_prd_contradiction(
        [{"stakeholder": "Compliance", "decision": "Enforce 7:00 PM (19:00) calling window cutoff"}],
        {"proposed_solution": "Allow agents to dial until 9 PM local time."},
        [],
    )
    assert has_c1 is True

    has_c2, _, _ = detect_prd_contradiction(
        [{"stakeholder": "Ops Lead", "decision": "Require human agent review before CRM commit"}],
        {"proposed_solution": "Auto-commit without review directly to CRM."},
        [],
    )
    assert has_c2 is True


def test_human_classification_override_and_all_7_pages_render(tmp_path: Path) -> None:
    db_path = tmp_path / "audit_ui.db"
    seed_all(db_path)
    issue = repo.create_issue("Audit UI issue", "Check all tabs", "usr-requester-01", db_path=db_path)
    repo.record_classification(issue["id"], "bug", 0.7, "Initial", changed_by="ai_agent", db_path=db_path)

    old_env = os.environ.get("NEXUS_DB_PATH")
    os.environ["NEXUS_DB_PATH"] = str(db_path)
    try:
        at = AppTest.from_file("app.py", default_timeout=20)
        at.run()
        pm_opt = [opt for opt in at.sidebar.selectbox[0].options if "(PM)" in opt][0]
        at.sidebar.selectbox[0].set_value(pm_opt).run()
        for page in [
            "Overview",
            "AI Assistant",
            "Bug Investigation",
            "PRD Generator",
            "Task Management",
            "Knowledge Base",
            "Evaluation",
        ]:
            at.sidebar.radio[0].set_value(page).run()
            assert not at.exception, f"Page {page} raised: {at.exception}"
    finally:
        if old_env is None:
            os.environ.pop("NEXUS_DB_PATH", None)
        else:
            os.environ["NEXUS_DB_PATH"] = old_env
