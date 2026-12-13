"""All five mandatory demonstration scenarios for Nexus AI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nexus_ai.db import repositories as repo


MANDATORY_SCENARIOS: list[dict[str, Any]] = [
    {
        "key": "scenario_1_ambiguous_bug",
        "name": "Scenario 1: Ambiguous Dashboard Bug",
        "badge": "Bug Investigation + Patch + Pytest + PR",
        "title": "Collection dashboard showing incorrect numbers",
        "initial_prompt": "The collection dashboard is showing incorrect numbers.",
        "suggested_followup": "Today's total recovered amount looks ~20% higher than settlement reports for West Zone.",
        "expected_flow": (
            "1) Asks focused clarifying questions (which metric/zone/expected vs actual). "
            "2) Queries sandbox DB & dashboard_service.py, finds REFUNDED payments counted alongside PAID. "
            "3) Proposes patch, runs real pytest, creates mock PR + Engineer approval gate."
        ),
    },
    {
        "key": "scenario_2_ambiguous_requirement",
        "name": "Scenario 2: Ambiguous Agent Productivity Requirement",
        "badge": "PM Discovery + Editable PRD + Tasks",
        "title": "Improve collection agent productivity with AI",
        "initial_prompt": "We need AI to improve agent productivity.",
        "suggested_followup": (
            "Agents spend 4 minutes after every call manually summarizing notes and checking payment history "
            "across 3 screens. Target: cut post-call wrap-up time by 40% without losing compliance accuracy."
        ),
        "expected_flow": (
            "1) Challenges generic 'add AI' assumption and probes bottleneck & KPIs. "
            "2) Checks Dialer v2 KB docs, generates versioned PRD with acceptance criteria & metrics. "
            "3) Requests PM sign-off and creates engineering tasks."
        ),
    },
    {
        "key": "scenario_3_compliance_reclass",
        "name": "Scenario 3: After-7-PM Compliance / Config Issue",
        "badge": "Investigation + Reclassification (Bug -> Config/Ops)",
        "title": "Agents blocked from calling customers after 7 PM",
        "initial_prompt": "The system is not allowing agents to call customers after 7 PM. Please fix this.",
        "suggested_followup": "Are customers in a different timezone, or should we show a compliance banner on the dialer?",
        "expected_flow": (
            "1) Inspects dialer logs (CALL_BLOCKED_COMPLIANCE_WINDOW), compliance_rules.json (max 19:00), and RBI/TRAI KB rule. "
            "2) Reclassifies to config_or_ops in classification_history. "
            "3) Explains compliance policy clearly WITHOUT disabling the 7 PM restriction."
        ),
    },
    {
        "key": "scenario_4_conflicting_stakeholders",
        "name": "Scenario 4: Conflicting Stakeholder Requirements",
        "badge": "Multi-Stakeholder + PRD Conflict Guard",
        "title": "Export customer collection reports to CSV",
        "initial_prompt": "Allow Ops Managers to export full customer collection reports with unmasked phone numbers to CSV.",
        "suggested_followup": (
            "Compliance Lead (Kavya Nair): Finance & Compliance policy strictly requires all exported CSVs to "
            "mask customer phone numbers (last 4 digits only) and exclude personal email addresses."
        ),
        "expected_flow": (
            "1) Baseline PRD v1 agreed by Operations Lead (unmasked CSV export). "
            "2) Compliance Lead submits conflicting masking requirement. "
            "3) Agent flags prd_conflict instead of silently overwriting v1; PM resolves -> PRD v2."
        ),
    },
    {
        "key": "scenario_5_failed_autonomous_fix",
        "name": "Scenario 5: Failed Autonomous Fix & Escalation",
        "badge": "Failing Pytest -> PR Blocked -> Clean Escalation",
        "title": "Late fee calculation wrong for partial payments",
        "initial_prompt": "Late fee calculation is wrong for partial payments on loan accounts like LN-1001.",
        "suggested_followup": "Please investigate billing_service.py and see why partial payments are still charged full 5% late fee.",
        "expected_flow": (
            "1) Inspects billing_service.py and test_billing_service.py. "
            "2) If a naive fix breaks grace-period/VIP/ENTERPRISE tests, pytest fails -> PR creation is programmatically BLOCKED. "
            "3) Reverts broken patch and escalates cleanly with diff + pytest trace."
        ),
    },
]


def launch_scenario_issue(scenario_key: str, db_path: Path | None = None) -> dict[str, Any]:
    """Create a realistic issue initialized for one of the 5 mandatory scenarios."""
    match = next((s for s in MANDATORY_SCENARIOS if s["key"] == scenario_key), None)
    if not match:
        raise ValueError(f"Unknown scenario key: {scenario_key}")

    requester = repo.get_user_by_role("requester", db_path=db_path)
    pm = repo.get_user_by_role("pm", db_path=db_path)
    req_id = requester["id"] if requester else "usr-requester-01"

    issue = repo.create_issue(
        title=match["title"],
        initial_prompt=match["initial_prompt"],
        requester_id=req_id,
        priority="high" if "Bug" in match["name"] or "Failed" in match["name"] else "medium",
        db_path=db_path,
    )

    # For Scenario 4, pre-seed agreed PRD v1 from Ops Lead so Stakeholder B contradiction immediately tests conflict detection!
    if scenario_key == "scenario_4_conflicting_stakeholders":
        repo.record_classification(
            issue_id=issue["id"],
            new_classification="new_feature",
            confidence=0.92,
            rationale="New CSV collection report export capability requested by Operations Lead.",
            evidence=["Initial request from Ops Lead"],
            changed_by="ai_agent",
            db_path=db_path,
        )
        repo.upsert_prd_version(
            issue_id=issue["id"],
            title="Customer Collection CSV Export",
            sections={
                "problem_statement": "Operations managers need quick CSV exports of daily collections for callback follow-ups.",
                "affected_users": "Collections Operations Managers",
                "proposed_solution": "Export daily collections table to CSV with account, phone, zone, amount, and status.",
                "alternatives_considered": "Manual SQL reports by data team (too slow).",
                "edge_cases": "Large date ranges (>10k rows) should stream asynchronously.",
                "dependencies": "sandbox_app/services/export_service.py",
                "unanswered_questions": "Confirm PII masking requirements with Compliance.",
            },
            acceptance_criteria=[
                "Ops Manager can download daily collection CSV by zone.",
                "Export includes full unmasked customer phone numbers for immediate callback.",
            ],
            success_metrics=["Reduce manual Ops reporting time by 80%"],
            agreed_decisions=[
                {
                    "stakeholder": "Priya Sharma (Operations Lead)",
                    "decision": "Allow Ops Managers to export full customer phone numbers without masking for callback efficiency.",
                }
            ],
            change_summary="PRD v1 agreed by Operations Lead",
            authored_by="ai_agent",
            status="approved",
            db_path=db_path,
        )
        repo.add_message(
            issue_id=issue["id"],
            sender_type="assistant",
            sender_label="Nexus AI Agent",
            content=(
                "I have created **PRD v1 (Customer Collection CSV Export)** reflecting Operations Lead Priya Sharma's "
                "requirement for unmasked phone callback exports. Before finalizing engineering tasks, I recommend "
                "having Compliance / Finance review this against PII export policies."
            ),
            db_path=db_path,
        )

    # For Scenario 3, record initial provisional classification so reclassification to config_or_ops is crystal clear!
    if scenario_key == "scenario_3_compliance_reclass":
        repo.record_classification(
            issue_id=issue["id"],
            new_classification="bug",
            confidence=0.55,
            rationale="Provisional initial framing: user reported system blocking outbound calls after 7 PM.",
            evidence=["User symptom description (pending log & compliance config check)"],
            changed_by="ai_agent",
            db_path=db_path,
        )

    # For Scenario 5, also create an investigation record ready for inspection
    if scenario_key == "scenario_5_failed_autonomous_fix":
        repo.record_classification(
            issue_id=issue["id"],
            new_classification="bug",
            confidence=0.88,
            rationale="User reported incorrect late-fee calculation on partial payments.",
            evidence=["LN-1001 reported fee discrepancy"],
            changed_by="ai_agent",
            db_path=db_path,
        )
        repo.get_or_create_investigation(issue["id"], db_path=db_path)

    return issue
