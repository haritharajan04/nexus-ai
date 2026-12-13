"""Tests for SQLite persistence, editable PRDs, stakeholder conflicts, RBAC, and followups."""

from __future__ import annotations

from pathlib import Path
import pytest

from nexus_ai.db import repositories as repo
from nexus_ai.db.seed import seed_all
from nexus_ai.knowledge.retriever import search_knowledge_items
from nexus_ai.workflows.hitl import (
    RBACPermissionError,
    decide_approval,
    resolve_prd_conflict,
    run_followup_sweep,
    save_human_prd_edit,
    validate_issue_resolution,
)
from nexus_ai.workflows.scenarios import MANDATORY_SCENARIOS, launch_scenario_issue


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    db = tmp_path / "test_nexus.db"
    seed_all(db)
    return db


def test_all_5_mandatory_scenarios_launch_cleanly(temp_db: Path) -> None:
    assert len(MANDATORY_SCENARIOS) == 5
    for sc in MANDATORY_SCENARIOS:
        issue = launch_scenario_issue(sc["key"], db_path=temp_db)
        assert issue["issue_key"].startswith("NX-")
    assert len(repo.list_issues(db_path=temp_db)) == 5


def test_editable_prd_and_conflict_resolution_scenario_4(temp_db: Path) -> None:
    issue = launch_scenario_issue("scenario_4_conflicting_stakeholders", db_path=temp_db)
    prd = repo.get_prd_for_issue(issue["id"], db_path=temp_db)
    assert prd is not None and prd["current_version"] == 1

    pm = repo.get_user("usr-pm-01", db_path=temp_db)
    edited = save_human_prd_edit(
        issue_id=issue["id"],
        editor_user=pm,
        title=prd["title"],
        sections=prd["versions"][0]["sections"],
        acceptance_criteria=prd["versions"][0]["acceptance_criteria"] + ["Include zone filter"],
        success_metrics=prd["versions"][0]["success_metrics"],
        change_summary="PM added zone filter",
        db_path=temp_db,
    )
    assert edited["current_version"] == 2

    conflict = repo.create_prd_conflict(
        prd_id=prd["id"],
        issue_id=issue["id"],
        section_key="data_security",
        existing_decision="Unmasked phone export",
        conflicting_requirement="Mask phone numbers per PII policy",
        ai_analysis="Direct contradiction",
        db_path=temp_db,
    )
    req_user = repo.get_user("usr-requester-01", db_path=temp_db)
    with pytest.raises(RBACPermissionError):
        resolve_prd_conflict(conflict["id"], req_user, "Force unmasked", db_path=temp_db)

    resolve_prd_conflict(conflict["id"], pm, "Mask phone numbers by default", db_path=temp_db)
    prd_after = repo.get_prd_for_issue(issue["id"], db_path=temp_db)
    assert prd_after["current_version"] == 3
    assert prd_after["status"] == "approved"


def test_rbac_approvals_validation_and_followups(temp_db: Path) -> None:
    issue = repo.create_issue("Test approval", "Need signoff", "usr-requester-01", db_path=temp_db)
    app = repo.create_approval(issue["id"], "signoff_prd", "prd-1", "pm", "Approve PRD", db_path=temp_db)

    eng = repo.get_user("usr-eng-01", db_path=temp_db)
    with pytest.raises(RBACPermissionError):
        decide_approval(app["id"], "approved", eng, db_path=temp_db)

    pm = repo.get_user("usr-pm-01", db_path=temp_db)
    res = decide_approval(app["id"], "approved", pm, notes="Looks good", db_path=temp_db)
    assert res["status"] == "approved"

    # Requester reopen then confirm
    req = repo.get_user("usr-requester-01", db_path=temp_db)
    reopen_res = validate_issue_resolution(issue["id"], req, confirmed_fixed=False, notes="Still broken", db_path=temp_db)
    assert reopen_res["reopen_count"] == 1
    close_res = validate_issue_resolution(issue["id"], req, confirmed_fixed=True, notes="Verified", db_path=temp_db)
    assert close_res["status"] == "closed"

    # Blocked task triggers followup sweep
    repo.create_engineering_task(issue["id"], "Blocked task", "Desc", blockers=["Waiting on risk team"], db_path=temp_db)
    created_followups = run_followup_sweep(db_path=temp_db)
    assert len(created_followups) >= 1


def test_knowledge_staleness_filtering(temp_db: Path) -> None:
    hits = search_knowledge_items("dialer calling window 9pm 7pm", include_inactive=False, db_path=temp_db)
    assert all(h["is_active"] for h in hits)
    assert not any("OUTDATED" in h["title"] for h in hits)
