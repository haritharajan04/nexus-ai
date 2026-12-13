"""End-to-end execution of all five mandatory demonstration scenarios, including deliberately failed tests."""

from __future__ import annotations

from pathlib import Path
import pytest

from nexus_ai.agent.tools import ToolContext, execute_tool
from nexus_ai.config import SANDBOX_ROOT
from nexus_ai.db import repositories as repo
from nexus_ai.db.seed import seed_all
from nexus_ai.knowledge.retriever import search_knowledge_items
from nexus_ai.workflows.hitl import (
    RBACPermissionError,
    decide_approval,
    resolve_prd_conflict,
    save_human_prd_edit,
    validate_issue_resolution,
)
from nexus_ai.workflows.scenarios import launch_scenario_issue
from sandbox_app.seed_sandbox import SANDBOX_LOGS_PATH, reset_sandbox, seed_sandbox_db


@pytest.fixture
def scenario_env(tmp_path: Path):
    db_path = tmp_path / "all_5_scenarios.db"
    sb_db = tmp_path / "all_5_sandbox.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)
    reset_sandbox(restore_code=True)
    yield db_path, sb_db
    reset_sandbox(restore_code=True)


def test_scenario_1_ambiguous_bug_failing_baseline_then_fix_pr_and_validation(scenario_env) -> None:
    """Scenario 1: Ambiguous bug -> failing baseline pytest -> real patch -> passing pytest -> mock PR -> validation."""
    db_path, sb_db = scenario_env
    issue = launch_scenario_issue("scenario_1_ambiguous_bug", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db, sandbox_logs_path=SANDBOX_LOGS_PATH)

    # Clarifying turn saved
    repo.add_message(
        issue["id"],
        "user",
        "Today's total recovered amount looks ~20% higher than settlement reports for West Zone.",
        sender_user_id="usr-requester-01",
        db_path=db_path,
    )
    execute_tool(
        "classify_issue",
        {
            "category": "bug",
            "confidence": 0.95,
            "rationale": "West Zone rollup double-counts REFUNDED payments.",
            "evidence": ["collections_payments", "daily_rollups"],
        },
        ctx,
    )
    _, db_res = execute_tool(
        "query_sandbox_db",
        {"sql_query": "SELECT status, SUM(amount) AS total FROM collections_payments WHERE zone='West' GROUP BY status"},
        ctx,
    )
    assert db_res["row_count"] == 2

    # Deliberately failing baseline pytest
    _, pre_test = execute_tool("run_sandbox_pytest", {"test_path": "sandbox_app/tests/test_dashboard_service.py"}, ctx)
    assert pre_test["passed"] is False and pre_test["exit_code"] == 1

    # Propose real fix
    orig = (SANDBOX_ROOT / "services" / "dashboard_service.py").read_text(encoding="utf-8")
    fixed = orig.replace("status IN ('PAID', 'REFUNDED')", "status = 'PAID'")
    st_patch, patch_res = execute_tool(
        "propose_sandbox_patch",
        {
            "branch_name": "fix/scenario-1-dashboard",
            "file_path": "services/dashboard_service.py",
            "new_content": fixed,
            "hypothesis": "Exclude REFUNDED payments from collection totals.",
        },
        ctx,
    )
    assert st_patch == "success" and "status = 'PAID'" in patch_res["diff"]

    # Real pytest now passes
    _, post_test = execute_tool("run_sandbox_pytest", {"test_path": "sandbox_app/tests/test_dashboard_service.py"}, ctx)
    assert post_test["passed"] is True and post_test["exit_code"] == 0

    # Mock PR + Engineer Approval + Requester Validation
    _, pr_res = execute_tool(
        "create_mock_pr",
        {
            "branch_name": "fix/scenario-1-dashboard",
            "title": "Fix West Zone double-counting",
            "summary": "Count only PAID transactions",
            "test_evidence": "2 passed",
        },
        ctx,
    )
    eng = repo.get_user("usr-eng-01", db_path=db_path)
    decide_approval(pr_res["approval_id"], "approved", eng, notes="LGTM after pytest pass", db_path=db_path)

    req = repo.get_user("usr-requester-01", db_path=db_path)
    val = validate_issue_resolution(issue["id"], req, confirmed_fixed=True, notes="Matches settlement report", db_path=db_path)
    assert val["status"] == "closed"


def test_scenario_2_ambiguous_requirement_prd_and_tasks(scenario_env) -> None:
    """Scenario 2: Ambiguous productivity requirement -> KB discovery -> PRD v1 -> PM signoff -> task."""
    db_path, sb_db = scenario_env
    issue = launch_scenario_issue("scenario_2_ambiguous_requirement", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    kb_hits = search_knowledge_items("agent productivity dialer wrap_up", top_k=3, db_path=db_path)
    assert any("Dialer v2" in h["title"] for h in kb_hits)

    execute_tool(
        "classify_issue",
        {"category": "new_feature", "confidence": 0.94, "rationale": "AI wrap-up summarizer", "evidence": ["Dialer v2 doc"]},
        ctx,
    )
    st_prd, prd_res = execute_tool(
        "generate_or_update_prd",
        {
            "title": "AI Call Wrap-Up Summarizer",
            "problem_statement": "Agents spend 4 minutes post-call writing notes across 3 screens.",
            "affected_users": "Collections Agents & Supervisors",
            "proposed_solution": "Auto-draft wrap-up notes + inline payment history panel.",
            "alternatives_considered": "Static templates only",
            "edge_cases": "Mask PII before summarization; fallback template on timeout.",
            "acceptance_criteria": ["Summary generated in <5s", "1-click agent edit before save"],
            "success_metrics": ["Cut post-call wrap-up time by 40%"],
        },
        ctx,
    )
    assert st_prd == "success" and prd_res["version"] == 1

    pm = repo.get_user("usr-pm-01", db_path=db_path)
    decide_approval(prd_res["approval_id"], "approved", pm, notes="Approved for sprint", db_path=db_path)
    assert len(repo.list_engineering_tasks(issue["id"], db_path=db_path)) == 1


def test_scenario_3_compliance_reclassification_preserves_policy(scenario_env) -> None:
    """Scenario 3: Provisional bug -> logs/config/KB evidence -> reclassify to config_or_ops without altering 7 PM rule."""
    db_path, sb_db = scenario_env
    issue = launch_scenario_issue("scenario_3_compliance_reclass", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db, sandbox_logs_path=SANDBOX_LOGS_PATH)

    _, logs = execute_tool("read_sandbox_logs", {"service": "dialer_service"}, ctx)
    assert any(e["event"] == "CALL_BLOCKED_COMPLIANCE_WINDOW" for e in logs["entries"])

    _, cfg = execute_tool("inspect_sandbox_config", {"config_key": "max_calling_hour_local"}, ctx)
    assert cfg["value"] == 19

    _, api_res = execute_tool("inspect_sandbox_api", {"method": "POST", "path": "/dialer/call", "params": {"local_hour": 20}}, ctx)
    assert api_res["status_code"] == 403 and api_res["body"]["code"] == "CALL_BLOCKED_COMPLIANCE_WINDOW"

    execute_tool(
        "reclassify_issue",
        {
            "new_category": "config_or_ops",
            "confidence": 0.98,
            "reason": "Intentional RBI/TRAI 7 PM calling compliance enforcement.",
            "evidence": ["compliance_rules.json", "CALL_BLOCKED_COMPLIANCE_WINDOW"],
        },
        ctx,
    )
    hist = repo.list_classification_history(issue["id"], db_path=db_path)
    assert [h["new_classification"] for h in hist] == ["bug", "config_or_ops"]

    # Compliance tests pass unchanged
    _, pt = execute_tool("run_sandbox_pytest", {"test_path": "sandbox_app/tests/test_dialer_service.py"}, ctx)
    assert pt["passed"] is True


def test_scenario_4_conflicting_stakeholders_blocks_silent_overwrite(scenario_env) -> None:
    """Scenario 4: Ops PRD v1 vs Compliance masking requirement -> conflict flagged -> PM resolves -> PRD v2."""
    db_path, sb_db = scenario_env
    issue = launch_scenario_issue("scenario_4_conflicting_stakeholders", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    # Compliance Lead posts conflicting requirement
    repo.add_message(
        issue["id"],
        "stakeholder",
        "Compliance requires all exported CSVs to mask customer phone numbers and exclude personal email.",
        sender_user_id="usr-admin-01",
        db_path=db_path,
    )
    _, prd_res = execute_tool(
        "generate_or_update_prd",
        {
            "title": "Customer Collection CSV Export",
            "problem_statement": "Export daily collections.",
            "affected_users": "Ops & Compliance",
            "proposed_solution": "Mask phone numbers and exclude personal email.",
            "alternatives_considered": "Unmasked export",
            "edge_cases": "Enforce PII masking in CSV exports.",
            "acceptance_criteria": ["Mask customer phone numbers to last 4 digits"],
            "success_metrics": ["Zero PII leaks"],
        },
        ctx,
    )
    assert prd_res.get("blocked_by_conflict") is True
    prd = repo.get_prd_for_issue(issue["id"], db_path=db_path)
    assert prd["current_version"] == 1 and prd["status"] == "conflict_blocked"

    conflicts = repo.list_prd_conflicts(issue["id"], db_path=db_path)
    assert len(conflicts) == 1 and conflicts[0]["status"] == "open"

    # Requester cannot resolve; PM resolves -> PRD v2
    req = repo.get_user("usr-requester-01", db_path=db_path)
    with pytest.raises(RBACPermissionError):
        resolve_prd_conflict(conflicts[0]["id"], req, "Override", db_path=db_path)

    pm = repo.get_user("usr-pm-01", db_path=db_path)
    resolve_prd_conflict(conflicts[0]["id"], pm, "Mask phone numbers by default; require admin audit token for raw export.", db_path=db_path)
    prd_after = repo.get_prd_for_issue(issue["id"], db_path=db_path)
    assert prd_after["current_version"] == 2 and prd_after["status"] == "approved"


def test_scenario_5_deliberately_failed_patch_blocks_pr_reverts_and_escalates(scenario_env) -> None:
    """Scenario 5: Naive patch fails real pytest -> PR blocked -> patch reverted -> clean escalation."""
    db_path, sb_db = scenario_env
    issue = launch_scenario_issue("scenario_5_failed_autonomous_fix", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db, sandbox_logs_path=SANDBOX_LOGS_PATH)

    # 1. Baseline pytest deliberately fails on Bug 2 (3 failed, 2 passed)
    _, base_pt = execute_tool("run_sandbox_pytest", {"test_path": "sandbox_app/tests/test_billing_service.py"}, ctx)
    assert base_pt["passed"] is False and base_pt["exit_code"] == 1

    # 2. Apply naive broken patch (drops grace-period waiver, VIP cap, and ENTERPRISE discount)
    orig = (SANDBOX_ROOT / "services" / "billing_service.py").read_text(encoding="utf-8")
    naive_patch = '''"""Naive broken patch that omits grace period, VIP cap, and ENTERPRISE SLA."""
def calculate_late_fee(principal_due: float, partial_paid: float = 0.0, days_overdue: int = 0, grace_period_days: int = 5, tier: str = "STANDARD") -> float:
    return round(max(0.0, principal_due - partial_paid) * 0.05, 2)

def summarize_account_fee(account, days_overdue):
    return {}
'''
    st_p, _ = execute_tool(
        "propose_sandbox_patch",
        {
            "branch_name": "fix/naive-billing-fee",
            "file_path": "services/billing_service.py",
            "new_content": naive_patch,
            "hypothesis": "Charge 5% on (principal_due - partial_paid).",
        },
        ctx,
    )
    assert st_p == "success"

    # 3. Real pytest deliberately FAILS on grace-period / VIP / ENTERPRISE regressions
    _, fail_pt = execute_tool("run_sandbox_pytest", {"test_path": "sandbox_app/tests/test_billing_service.py"}, ctx)
    assert fail_pt["passed"] is False and fail_pt["exit_code"] == 1
    assert "test_grace_period_waiver" in fail_pt["output"]
    assert "test_vip_late_fee_cap" in fail_pt["output"]
    assert "test_enterprise_tier_discount" in fail_pt["output"]

    # 4. PR creation MUST be programmatically blocked
    pr_status, pr_block = execute_tool(
        "create_mock_pr",
        {"branch_name": "fix/naive-billing-fee", "title": "Fix late fee", "summary": "Naive", "test_evidence": "failed"},
        ctx,
    )
    assert pr_status == "blocked_by_guardrail" and pr_block["blocked"] is True

    # 5. Revert broken patch & escalate cleanly
    rev_status, _ = execute_tool("revert_sandbox_patch", {"branch_name": "fix/naive-billing-fee", "file_path": "services/billing_service.py"}, ctx)
    assert rev_status == "success"
    assert (SANDBOX_ROOT / "services" / "billing_service.py").read_text(encoding="utf-8") == orig

    esc_status, esc_res = execute_tool(
        "escalate_issue",
        {
            "reason": "Naive partial-payment patch broke grace_period_waiver, VIP cap, and ENTERPRISE SLA tests.",
            "investigation_summary": "LN-1001 reproduces partial payment bug; contractual SLA rules require engineer review.",
            "failed_attempts": "fix/naive-billing-fee failed 3 regression tests in test_billing_service.py",
        },
        ctx,
    )
    assert esc_status == "success" and esc_res["escalated"] is True
    updated = repo.get_issue(issue["id"], db_path=db_path)
    assert updated["status"] == "escalated"
