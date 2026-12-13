"""Tests for code-enforced guardrails, real sandbox patching/pytest execution, and orchestrator loop."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from nexus_ai.agent.guardrails import GuardrailViolationError, resolve_sandbox_path, validate_readonly_sql
from nexus_ai.agent.orchestrator import run_agent_turn
from nexus_ai.agent.tools import ToolContext, execute_tool
from nexus_ai.config import SANDBOX_ROOT
from nexus_ai.db import repositories as repo
from nexus_ai.db.seed import seed_all
from sandbox_app.seed_sandbox import reset_sandbox, seed_sandbox_db


@pytest.fixture
def isolated_env(tmp_path: Path):
    db_path = tmp_path / "control.db"
    sb_db = tmp_path / "sandbox.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)
    reset_sandbox(restore_code=True)
    yield db_path, sb_db
    reset_sandbox(restore_code=True)


def test_sql_guardrail_blocks_mutations(isolated_env) -> None:
    db_path, _ = isolated_env
    assert validate_readonly_sql("SELECT * FROM collections_payments;", db_path=db_path) == "SELECT * FROM collections_payments"
    for bad in [
        "DELETE FROM collections_payments",
        "SELECT * FROM collections_payments; DROP TABLE daily_rollups;",
        "SELECT * FROM collections_payments -- comment",
        "PRAGMA table_info(collections_payments)",
    ]:
        with pytest.raises(GuardrailViolationError):
            validate_readonly_sql(bad, db_path=db_path)


def test_path_guardrail_blocks_traversal_and_compliance_write(isolated_env) -> None:
    db_path, _ = isolated_env
    with pytest.raises(GuardrailViolationError):
        resolve_sandbox_path("../../.env", allow_write=False, db_path=db_path)
    with pytest.raises(GuardrailViolationError):
        resolve_sandbox_path("config/compliance_rules.json", allow_write=True, db_path=db_path)
    with pytest.raises(GuardrailViolationError):
        resolve_sandbox_path("tests/test_dashboard_service.py", allow_write=True, db_path=db_path)


def test_real_sandbox_patch_pytest_and_pr_gate_scenario_1(isolated_env) -> None:
    """Propose real fix for Bug 1 -> real pytest passes -> mock PR allowed -> Engineer approves."""
    db_path, sb_db = isolated_env
    issue = repo.create_issue("Dashboard mismatch", "West zone numbers wrong", "usr-requester-01", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    # 1. Confirm baseline test FAILS before patch
    st_pre, res_pre = execute_tool("run_sandbox_pytest", {"test_path": "sandbox_app/tests/test_dashboard_service.py"}, ctx)
    assert st_pre == "success"
    assert res_pre["passed"] is False

    # 2. Apply real patch fixing status = 'PAID'
    orig = (SANDBOX_ROOT / "services" / "dashboard_service.py").read_text(encoding="utf-8")
    fixed = orig.replace("status IN ('PAID', 'REFUNDED')", "status = 'PAID'")
    st_patch, res_patch = execute_tool(
        "propose_sandbox_patch",
        {
            "branch_name": "fix/west-zone-paid-only",
            "file_path": "services/dashboard_service.py",
            "new_content": fixed,
            "hypothesis": "Exclude REFUNDED payments from dashboard rollup.",
        },
        ctx,
    )
    assert st_patch == "success"
    assert "status = 'PAID'" in res_patch["diff"]

    # 3. PR must still be BLOCKED before pytest passes
    st_blocked, _ = execute_tool(
        "create_mock_pr",
        {"branch_name": "fix/west-zone-paid-only", "title": "Fix rollup", "summary": "Fix", "test_evidence": "none"},
        ctx,
    )
    assert st_blocked == "blocked_by_guardrail"

    # 4. Run real pytest -> must PASS now!
    st_post, res_post = execute_tool("run_sandbox_pytest", {"test_path": "sandbox_app/tests/test_dashboard_service.py"}, ctx)
    assert st_post == "success"
    assert res_post["passed"] is True

    # 5. Now Mock PR succeeds and creates Engineer approval gate
    st_pr, res_pr = execute_tool(
        "create_mock_pr",
        {
            "branch_name": "fix/west-zone-paid-only",
            "title": "Fix West Zone double-counting",
            "summary": "Restrict aggregation to status = 'PAID'",
            "test_evidence": "2 passed",
        },
        ctx,
    )
    assert st_pr == "success"
    assert res_pr["pr_number"].startswith("PR-")
    assert res_pr["required_role"] == "engineer"


def test_failed_patch_blocks_pr_and_reverts_scenario_5(isolated_env) -> None:
    """Naive patch on billing_service.py fails real pytest -> PR blocked -> revert restores baseline."""
    db_path, sb_db = isolated_env
    issue = repo.create_issue("Late fee wrong", "Partial payment late fee wrong", "usr-requester-01", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    orig = (SANDBOX_ROOT / "services" / "billing_service.py").read_text(encoding="utf-8")
    # Naive broken fix: drops grace period check & enterprise discount!
    broken = '''"""Broken naive patch."""
def calculate_late_fee(principal_due: float, partial_paid: float = 0.0, days_overdue: int = 0, grace_period_days: int = 5, tier: str = "STANDARD") -> float:
    return round(max(0.0, principal_due - partial_paid) * 0.05, 2)

def summarize_account_fee(account, days_overdue):
    return {}
'''
    execute_tool(
        "propose_sandbox_patch",
        {
            "branch_name": "fix/naive-fee",
            "file_path": "services/billing_service.py",
            "new_content": broken,
            "hypothesis": "Subtract partial_paid from principal_due",
        },
        ctx,
    )
    _, test_res = execute_tool("run_sandbox_pytest", {"test_path": "sandbox_app/tests/test_billing_service.py"}, ctx)
    assert test_res["passed"] is False
    assert "test_grace_period_waiver" in test_res["output"]

    pr_status, _ = execute_tool(
        "create_mock_pr",
        {"branch_name": "fix/naive-fee", "title": "Naive", "summary": "Naive", "test_evidence": "failed"},
        ctx,
    )
    assert pr_status == "blocked_by_guardrail"

    rev_status, _ = execute_tool("revert_sandbox_patch", {"branch_name": "fix/naive-fee", "file_path": "services/billing_service.py"}, ctx)
    assert rev_status == "success"
    assert (SANDBOX_ROOT / "services" / "billing_service.py").read_text(encoding="utf-8") == orig


class _MockLLMForOrchestrator:
    """Deterministic fake OpenAI client verifying the real orchestrator tool loop & persistence."""

    def __init__(self) -> None:
        self.calls = 0

    def chat_completion(self, messages, tools=None, model=None, temperature=0.2):
        self.calls += 1
        if self.calls == 1:
            return {
                "model": "mock-gpt-4o",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "name": "inspect_sandbox_config",
                        "arguments_raw": json.dumps({"config_key": "max_calling_hour_local"}),
                    },
                    {
                        "id": "call_2",
                        "name": "reclassify_issue",
                        "arguments_raw": json.dumps(
                            {
                                "new_category": "config_or_ops",
                                "confidence": 0.96,
                                "reason": "7 PM block is intentional RBI/TRAI compliance policy.",
                                "evidence": ["compliance_rules.json"],
                            }
                        ),
                    },
                ],
                "prompt_tokens": 200,
                "completion_tokens": 60,
                "estimated_cost_usd": 0.0011,
                "latency_ms": 120,
            }
        return {
            "model": "mock-gpt-4o",
            "content": "Calls after 7 PM are intentionally blocked by RBI/TRAI compliance rules.",
            "tool_calls": [],
            "prompt_tokens": 250,
            "completion_tokens": 30,
            "estimated_cost_usd": 0.0009,
            "latency_ms": 95,
        }


def test_orchestrator_executes_tools_and_logs_trace(isolated_env) -> None:
    db_path, sb_db = isolated_env
    issue = repo.create_issue("7 PM call block", "Cannot call after 7 PM", "usr-requester-01", db_path=db_path)
    repo.record_classification(issue["id"], "bug", 0.55, "Initial framing", db_path=db_path)

    res = run_agent_turn(
        issue_id=issue["id"],
        user_message="Please fix this",
        api_key=None,
        db_path=db_path,
        sandbox_db_path=sb_db,
        llm_client=_MockLLMForOrchestrator(),
    )
    assert res["status"] == "completed"
    assert len(res["tools_executed"]) == 2
    updated = repo.get_issue(issue["id"], db_path=db_path)
    assert updated["current_classification"] == "config_or_ops"
    runs = repo.list_agent_runs_with_tools(issue["id"], db_path=db_path)
    assert len(runs) == 1 and len(runs[0]["tool_calls"]) == 2


def test_search_sandbox_code_handles_multiword_and_filename_queries(isolated_env) -> None:
    db_path, sb_db = isolated_env
    issue = repo.create_issue("Dashboard mismatch", "Numbers wrong", "usr-requester-01", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    st_multi, res_multi = execute_tool("search_sandbox_code", {"query": "dashboard_service rollup"}, ctx)
    assert st_multi == "success"
    assert res_multi["count"] > 0
    assert res_multi["matches"][0]["file"] == "services/dashboard_service.py"

    st_file, res_file = execute_tool("search_sandbox_code", {"query": "dashboard_service.py"}, ctx)
    assert st_file == "success"
    assert res_file["count"] == 1
    assert res_file["matches"][0]["file"] == "services/dashboard_service.py"

    st_miss, res_miss = execute_tool("search_sandbox_code", {"query": "zzz_nonexistent_symbol_123"}, ctx)
    assert st_miss == "success"
    assert res_miss["count"] == 0 and res_miss["matches"] == []


def test_reclassify_issue_supports_all_five_categories_and_rejects_unclassified(isolated_env) -> None:
    db_path, sb_db = isolated_env
    orig_issue = repo.create_issue("Original duplicate target", "Existing issue", "usr-requester-01", db_path=db_path)
    issue = repo.create_issue("AI productivity", "Improve support productivity with AI", "usr-requester-01", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    from nexus_ai.agent.tools import ReclassifyIssueArgs, get_openai_tool_schemas

    allowed = ("bug", "new_feature", "enhancement", "config_or_ops", "duplicate")
    reclassify_schema = next(s["function"]["parameters"] for s in get_openai_tool_schemas() if s["function"]["name"] == "reclassify_issue")
    assert set(reclassify_schema["properties"]["new_category"]["enum"]) == set(allowed)
    assert set(ReclassifyIssueArgs.model_json_schema()["properties"]["new_category"]["enum"]) == set(allowed)

    # Reject 'unclassified' (reproduces original validation failure)
    st_bad, res_bad = execute_tool(
        "reclassify_issue",
        {"new_category": "unclassified", "confidence": 0.9, "reason": "Not in sandbox"},
        ctx,
    )
    assert st_bad == "error"
    assert "ReclassifyIssueArgs" in res_bad["error"]

    # Every allowed category succeeds and persists exact new_classification
    for idx, cat in enumerate(allowed):
        payload = {
            "new_category": cat if idx % 2 == 0 else None,
            "new_classification": cat if idx % 2 == 1 else None,
            "confidence": 0.9,
            "reason": f"Test classification to {cat}",
            "evidence": [f"evidence-{cat}"],
        }
        payload = {k: v for k, v in payload.items() if v is not None}
        if cat == "duplicate":
            payload["duplicate_of_issue_key"] = orig_issue["issue_key"]
        st_ok, res_ok = execute_tool("reclassify_issue", payload, ctx)
        assert st_ok == "success", f"Failed for {cat}: {res_ok}"
        assert res_ok["new_classification"] == cat
        assert repo.get_issue(issue["id"], db_path=db_path)["current_classification"] == cat


def test_inspect_sandbox_api_routing_rejects_file_paths_and_unknown_404(isolated_env) -> None:
    db_path, sb_db = isolated_env
    issue = repo.create_issue("AI support request", "Summarise tickets", "usr-requester-01", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    # Reproduces misrouted filesystem path /sandbox_app/services/ai_support
    st_fs, res_fs = execute_tool("inspect_sandbox_api", {"method": "GET", "path": "/sandbox_app/services/ai_support"}, ctx)
    assert st_fs == "error"
    assert "search_sandbox_code" in res_fs["error"]
    assert "/catalog" in res_fs["error"]

    # Real catalog and real route with query params work cleanly
    st_cat, res_cat = execute_tool("inspect_sandbox_api", {"method": "GET", "path": "/catalog"}, ctx)
    assert st_cat == "success"
    assert any(ep["path"] == "/collections/dashboard" for ep in res_cat["endpoints"])

    st_dash, res_dash = execute_tool("inspect_sandbox_api", {"method": "GET", "path": "/collections/dashboard?zone=West"}, ctx)
    assert st_dash == "success"
    assert res_dash["status_code"] == 200

    # Unknown API route still returns genuine 404 with valid_endpoints hint (no invented endpoints)
    st_404, res_404 = execute_tool("inspect_sandbox_api", {"method": "GET", "path": "/api/nonexistent"}, ctx)
    assert st_404 == "success"
    assert res_404["status_code"] == 404
    assert "valid_endpoints" in res_404["body"]


def test_classification_reused_when_context_unchanged(isolated_env) -> None:
    db_path, sb_db = isolated_env
    issue = repo.create_issue("AI summary", "Add AI call summary", "usr-requester-01", db_path=db_path)
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    st1, r1 = execute_tool("classify_issue", {"category": "new_feature", "confidence": 0.9, "rationale": "Net new"}, ctx)
    assert st1 == "success" and r1.get("reused") is None
    assert len(repo.list_classification_history(issue["id"], db_path=db_path)) == 1

    # Calling classify_issue or reclassify_issue again with same category & unchanged context reuses result cleanly
    st2, r2 = execute_tool("classify_issue", {"category": "new_feature", "confidence": 0.92, "rationale": "Repeat"}, ctx)
    assert st2 == "success" and r2.get("reused") is True
    st3, r3 = execute_tool("reclassify_issue", {"new_category": "new_feature", "reason": "Same"}, ctx)
    assert st3 == "success" and r3.get("reused") is True
    assert len(repo.list_classification_history(issue["id"], db_path=db_path)) == 1

    # Different category / changed evidence still records a new transition
    st4, r4 = execute_tool("reclassify_issue", {"new_category": "enhancement", "reason": "Extends dialer"}, ctx)
    assert st4 == "success" and r4.get("reused") is None
    assert len(repo.list_classification_history(issue["id"], db_path=db_path)) == 2


def test_orchestrator_dedups_duplicate_tool_calls_and_emits_progress(isolated_env) -> None:
    db_path, sb_db = isolated_env
    issue = repo.create_issue("Dedup check", "Check dialer logs twice", "usr-requester-01", db_path=db_path)

    class _DupToolMockLLM:
        def __init__(self) -> None:
            self.calls: list[list[dict]] = []

        def chat_completion(self, messages, tools=None, model=None, temperature=0.2):
            self.calls.append([dict(m) for m in messages])
            if len(self.calls) == 1:
                return {
                    "model": "mock",
                    "content": "",
                    "tool_calls": [
                        {"id": "c1", "name": "inspect_sandbox_config", "arguments_raw": "{}"},
                        {"id": "c2", "name": "inspect_sandbox_config", "arguments_raw": "{}"},
                    ],
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "estimated_cost_usd": 0.0,
                    "latency_ms": 10,
                }
            return {
                "model": "mock",
                "content": "Done after cached check.",
                "tool_calls": [],
                "prompt_tokens": 110,
                "completion_tokens": 10,
                "estimated_cost_usd": 0.0,
                "latency_ms": 10,
            }

    events: list[str] = []
    mock = _DupToolMockLLM()
    res = run_agent_turn(
        issue_id=issue["id"],
        user_message="Check config",
        persist_user_message=False,
        db_path=db_path,
        sandbox_db_path=sb_db,
        llm_client=mock,
        progress_callback=lambda phase, _: events.append(phase),
    )
    assert res["status"] == "completed"
    assert res["tools_executed"][0]["cached"] is False
    assert res["tools_executed"][1]["cached"] is True
    assert res["tools_executed"][1]["duration_ms"] == 0
    assert "llm_start" in events and "tool_done" in events and "complete" in events
    # Duplicate tool payload sent back to LLM is compacted rather than duplicated verbatim
    second_call_tool_msgs = [m["content"] for m in mock.calls[1] if m.get("role") == "tool"]
    assert len(second_call_tool_msgs) == 2
    assert '"cached":true' in second_call_tool_msgs[1]
    # Static system prompt remains at messages[0] and does not contain per-issue state
    assert "CURRENT ISSUE STATE" not in mock.calls[0][0]["content"]


def test_scenario_1_investigation_continues_past_triage_and_config_promises(isolated_env) -> None:
    """Reproduces NX-107 premature stop after classify_issue + inspect_sandbox_config and verifies continuation."""
    db_path, sb_db = isolated_env
    issue = repo.create_issue(
        "Collection dashboard showing incorrect numbers",
        "The collection dashboard is showing incorrect numbers.",
        "usr-requester-01",
        db_path=db_path,
    )
    repo.add_message(
        issue["id"],
        "assistant",
        "1. Does this happen for all user roles? 2. Were there recent pipeline changes?",
        sender_label="Nexus AI Agent",
        db_path=db_path,
    )

    class _NX107StallMockLLM:
        def __init__(self) -> None:
            self.calls: list[list[dict]] = []

        def chat_completion(self, messages, tools=None, model=None, temperature=0.2):
            self.calls.append([dict(m) for m in messages])
            step = len(self.calls)
            if step == 1:
                return {
                    "model": "mock-qwen",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "t1",
                            "name": "classify_issue",
                            "arguments_raw": json.dumps({"category": "config_or_ops", "rationale": "Mentions pipeline and dashboard"}),
                        },
                        {"id": "t2", "name": "inspect_sandbox_config", "arguments_raw": "{}"},
                    ],
                    "prompt_tokens": 120,
                    "completion_tokens": 30,
                    "estimated_cost_usd": 0.0,
                    "latency_ms": 10,
                }
            if step == 2:
                # Reproduces exact NX-107 failure: promises to query DB / inspect code without calling tools
                return {
                    "model": "mock-qwen",
                    "content": "I will now inspect the sandbox code and I will start by querying the sandbox database.",
                    "tool_calls": [],
                    "prompt_tokens": 140,
                    "completion_tokens": 25,
                    "estimated_cost_usd": 0.0,
                    "latency_ms": 10,
                }
            if step == 3:
                return {
                    "model": "mock-qwen",
                    "content": "",
                    "tool_calls": [
                        {"id": "t3", "name": "query_sandbox_db", "arguments_raw": json.dumps({"sql_query": "SELECT zone, status, SUM(amount) AS total FROM collections_payments GROUP BY zone, status ORDER BY zone, status"})},
                        {"id": "t4", "name": "search_sandbox_code", "arguments_raw": json.dumps({"query": "dashboard_service rollup"})},
                        {"id": "t5", "name": "read_sandbox_code", "arguments_raw": json.dumps({"path": "services/dashboard_service.py", "start_line": 24, "end_line": 106})},
                    ],
                    "prompt_tokens": 180,
                    "completion_tokens": 40,
                    "estimated_cost_usd": 0.0,
                    "latency_ms": 10,
                }
            if step == 4:
                return {
                    "model": "mock-qwen",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "t6",
                            "name": "reclassify_issue",
                            "arguments_raw": json.dumps(
                                {
                                    "new_category": "bug",
                                    "confidence": 0.96,
                                    "reason": "dashboard_service.py includes REFUNDED alongside PAID in rollup SQL.",
                                    "evidence": ["services/dashboard_service.py:35", "collections_payments West REFUNDED 20000.0"],
                                }
                            ),
                        }
                    ],
                    "prompt_tokens": 200,
                    "completion_tokens": 30,
                    "estimated_cost_usd": 0.0,
                    "latency_ms": 10,
                }
            return {
                "model": "mock-qwen",
                "content": (
                    "**Findings:** `query_sandbox_db` shows West PAID=100000.0 and REFUNDED=20000.0; "
                    "`read_sandbox_code` on `services/dashboard_service.py` line 35/96 shows `status IN ('PAID', 'REFUNDED')`.\n"
                    "**Root Cause:** `get_collection_summary` and `recompute_daily_rollups` include `REFUNDED` rows.\n"
                    "**Recommended Fix:** Filter strictly `status = 'PAID'`.\n"
                    "**Test Cases:** `test_dashboard_excludes_refunded_payments`, `test_recompute_daily_rollups_matches_settlement`."
                ),
                "tool_calls": [],
                "prompt_tokens": 220,
                "completion_tokens": 60,
                "estimated_cost_usd": 0.0,
                "latency_ms": 10,
            }

    mock = _NX107StallMockLLM()
    res = run_agent_turn(
        issue_id=issue["id"],
        user_message=(
            "The incorrect numbers appear for all user roles. There was a recent change to the collection data "
            "processing pipeline. I haven't checked whether the issue persists in the sandbox environment. "
            "Please investigate the pipeline and dashboard code to identify the root cause."
        ),
        sender_user_id="usr-admin-01",
        sender_type="stakeholder",
        sender_label="Kavya Nair (ADMIN)",
        persist_user_message=True,
        db_path=db_path,
        sandbox_db_path=sb_db,
        llm_client=mock,
    )
    executed_names = [t["tool"] for t in res["tools_executed"]]
    assert "query_sandbox_db" in executed_names
    assert "search_sandbox_code" in executed_names
    assert "read_sandbox_code" in executed_names
    assert repo.get_issue(issue["id"], db_path=db_path)["current_classification"] == "bug"
    inv = repo.get_or_create_investigation(issue["id"], db_path=db_path)
    assert len(inv["db_findings"]) >= 1
    assert len(inv["code_findings"]) >= 1
    assert "Root Cause" in res["reply"] and "Recommended Fix" in res["reply"]


def test_cross_issue_context_contamination_and_unrelated_linking_blocked(isolated_env) -> None:
    """Reproduces NX-111 CSV vs AI prioritisation contamination and enforces anchoring & topic coherence."""
    db_path, sb_db = isolated_env
    from nexus_ai.agent.orchestrator import _build_context_snapshot
    from nexus_ai.workflows.scenarios import launch_scenario_issue

    csv_issue = launch_scenario_issue("scenario_4_conflicting_stakeholders", db_path=db_path)
    csv_ctx = ToolContext(csv_issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    ai_issue = repo.create_issue(
        "AI-powered customer prioritisation",
        "Introduce an AI-powered customer prioritisation feature for payment reminders and call scheduling.",
        "usr-requester-01",
        db_path=db_path,
    )
    ai_ctx = ToolContext(ai_issue["id"], db_path=db_path, sandbox_db_path=sb_db)
    st_prd, _ = execute_tool(
        "generate_or_update_prd",
        {
            "title": "AI-Powered Customer Prioritisation",
            "problem_statement": "Prioritise collections customers with AI payment reminders and call scheduling.",
            "affected_users": "Collections Ops & Compliance",
            "proposed_solution": "Recommend payment reminders and follow-up calls with human approval.",
            "alternatives_considered": "Manual queue sorting without AI.",
            "edge_cases": "Escalate disputed accounts to senior agents.",
            "agreed_decisions": [{"decision": "Require human approval before customer-facing reminder or call scheduling", "stakeholder": "Compliance"}],
        },
        ai_ctx,
    )
    assert st_prd == "success"

    # 1. Context snapshot on CSV issue flags topic mismatch when AI prioritisation prompt is injected there
    snap_mismatch = _build_context_snapshot(
        csv_issue["id"],
        "Operations wants automatic payment reminders and call scheduling while Compliance requires human approval.",
        db_path=db_path,
    )
    assert f"ANCHORED ISSUE" in snap_mismatch and csv_issue["issue_key"] in snap_mismatch
    assert "TOPIC MISMATCH WARNING" in snap_mismatch

    # 2. Attaching AI prioritisation conflict or ENG-201-style mixed title/body onto CSV issue is blocked
    st_cf_bad, res_cf_bad = execute_tool(
        "flag_prd_conflict",
        {
            "section_key": "customer_actions",
            "existing_decision": "Automatic payment reminders and call scheduling",
            "existing_stakeholder": "Operations Manager",
            "conflicting_requirement": "Require human approval before payment reminders or call scheduling",
            "conflicting_stakeholder": "Compliance Manager",
            "ai_analysis": "Automation vs approval conflict",
        },
        csv_ctx,
    )
    assert st_cf_bad == "blocked_by_guardrail" and res_cf_bad["blocked"] is True
    assert len(repo.list_prd_conflicts(csv_issue["id"], db_path=db_path)) == 0

    st_t_bad, res_t_bad = execute_tool(
        "create_engineering_task",
        {
            "title": f"Escalate {csv_issue['issue_key']}: Export customer collection reports to CSV - Conflicting Requirements",
            "description": "Automatic execution of payment reminders and call scheduling vs mandatory human approval.",
            "task_type": "bug_escalation",
            "priority": "high",
        },
        csv_ctx,
    )
    assert st_t_bad == "blocked_by_guardrail" and res_t_bad["blocked"] is True
    assert len(repo.list_engineering_tasks(csv_issue["id"], db_path=db_path)) == 0

    # 3. Referencing CSV issue key inside AI issue task/escalation is blocked
    st_foreign, res_foreign = execute_tool(
        "escalate_issue",
        {
            "reason": f"Escalate {csv_issue['issue_key']} conflict on AI customer prioritisation",
            "investigation_summary": "Operations vs Compliance on AI customer prioritisation reminders.",
        },
        ai_ctx,
    )
    assert st_foreign == "blocked_by_guardrail" and res_foreign["blocked"] is True

    # 4. Foreign ai_correction tied to CSV issue & unrelated compliance/CSV rules are filtered out of AI issue search/snapshot
    repo.create_knowledge_item(
        item_type="ai_correction",
        title=f"{csv_issue['issue_key']}: Export customer collection reports to CSV - Conflicting Requirements",
        content="AI-powered customer prioritisation is separate from CSV export.",
        source_issue_id=csv_issue["id"],
        db_path=db_path,
    )
    repo.create_knowledge_item(
        item_type="ai_correction",
        title="AI Correction: Clarify Compliance Manager Requirement without key",
        content="From another issue thread.",
        source_issue_id=csv_issue["id"],
        db_path=db_path,
    )
    ai_conflict_query = (
        "Operations Manager wants AI to automatically send payment reminders and schedule collection calls. "
        "Compliance Manager requires human approval before any customer-facing action."
    )
    _, kb_res = execute_tool("search_knowledge", {"query": ai_conflict_query, "top_k": 5}, ai_ctx)
    assert all(csv_issue["issue_key"] not in item.get("title", "") for item in kb_res["items"])
    assert all("Clarify Compliance Manager" not in item.get("title", "") for item in kb_res["items"])
    assert all("RBI / TRAI Calling Hours" not in item.get("title", "") for item in kb_res["items"])
    assert all("PII Masking Policy" not in item.get("title", "") for item in kb_res["items"])
    ai_snap = _build_context_snapshot(ai_issue["id"], ai_conflict_query, db_path=db_path)
    assert "RBI / TRAI Calling Hours" not in ai_snap
    assert "PII Masking Policy" not in ai_snap
    assert "STAKEHOLDER CONFLICT WORKFLOW" in ai_snap

    # 5. Valid conflict flagging on the properly anchored AI issue succeeds cleanly
    st_cf_ok, res_cf_ok = execute_tool(
        "flag_prd_conflict",
        {
            "section_key": "customer_actions",
            "existing_decision": "Require human approval before payment reminders or call scheduling",
            "existing_stakeholder": "Compliance Manager",
            "conflicting_requirement": "Automatically send payment reminders and schedule calls",
            "conflicting_stakeholder": "Operations Manager",
            "ai_analysis": "Customer-facing automation vs human approval",
        },
        ai_ctx,
    )
    assert st_cf_ok == "success" and res_cf_ok["prd_status"] == "conflict_blocked"


def test_duplicate_escalation_task_and_open_conflict_task_blocked(isolated_env) -> None:
    """Prevents duplicate escalation tasks (ENG-201 + ENG-202) and blocks feature tasks on open conflicts."""
    db_path, sb_db = isolated_env
    issue = repo.create_issue(
        "AI-powered customer prioritisation",
        "Prioritise customer reminders and call scheduling with approval.",
        "usr-requester-01",
        db_path=db_path,
    )
    ctx = ToolContext(issue["id"], db_path=db_path, sandbox_db_path=sb_db)
    st_prd, _ = execute_tool(
        "generate_or_update_prd",
        {
            "title": "AI-Powered Customer Prioritisation",
            "problem_statement": "Prioritise reminders and call scheduling.",
            "affected_users": "Ops & Compliance",
            "proposed_solution": "AI recommendations with human approval.",
            "alternatives_considered": "Manual review only.",
            "edge_cases": "Hold disputed customers pending review.",
            "agreed_decisions": [{"decision": "Require human approval before customer-facing action", "stakeholder": "Compliance"}],
        },
        ctx,
    )
    assert st_prd == "success"
    st_cf, res_cf = execute_tool(
        "flag_prd_conflict",
        {
            "section_key": "customer_actions",
            "existing_decision": "Require human approval before payment reminders or call scheduling",
            "existing_stakeholder": "Compliance",
            "conflicting_requirement": "Automatically send payment reminders and schedule calls",
            "conflicting_stakeholder": "Operations",
            "ai_analysis": "Conflict on human approval vs automatic execution",
        },
        ctx,
    )
    assert st_cf == "success" and "conflict_id" in res_cf

    # Implementation feature_task is blocked while PRD conflict remains open
    st_feat, res_feat = execute_tool(
        "create_engineering_task",
        {
            "title": "Implement AI customer prioritisation workflow",
            "description": "Build automated payment reminders and call scheduling engine.",
            "task_type": "feature_task",
        },
        ctx,
    )
    assert st_feat == "blocked_by_guardrail" and res_feat["blocked"] is True

    # Creating escalation once creates 1 task; subsequent escalate_issue / create_engineering_task reuses it
    st_esc1, r_esc1 = execute_tool(
        "create_engineering_task",
        {
            "title": "Escalate AI customer prioritisation conflict",
            "description": "Joint Operations and Compliance review for payment reminders and call scheduling.",
            "task_type": "bug_escalation",
            "priority": "high",
        },
        ctx,
    )
    assert st_esc1 == "success"
    st_esc2, r_esc2 = execute_tool(
        "escalate_issue",
        {
            "reason": "AI customer prioritisation stakeholder conflict",
            "investigation_summary": "Operations wants automatic payment reminders and call scheduling vs Compliance human approval.",
        },
        ctx,
    )
    assert st_esc2 == "success" and r_esc2["reused_existing_task"] is True
    assert r_esc2["task_key"] == r_esc1["task_key"]
    tasks = repo.list_engineering_tasks(issue["id"], db_path=db_path)
    assert len(tasks) == 1


def test_propose_patch_rejects_syntax_error_and_api_stays_import_safe(tmp_path: Path) -> None:
    """Syntax errors in propose_sandbox_patch must not corrupt sandbox files or crash app import."""
    from sandbox_app.seed_sandbox import SANDBOX_ROOT, reset_sandbox

    db_path = tmp_path / "syntax_guard.db"
    sb_db = tmp_path / "syntax_guard_sb.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)
    reset_sandbox(restore_code=True)

    target = SANDBOX_ROOT / "services" / "dashboard_service.py"
    original = target.read_text(encoding="utf-8")
    issue = repo.create_issue("Dashboard bug", "Fix dashboard", "usr-requester-01", db_path=db_path)
    ctx = ToolContext(issue_id=issue["id"], db_path=db_path, sandbox_db_path=sb_db)

    status, res = execute_tool(
        "propose_sandbox_patch",
        {
            "branch_name": "fix/broken-syntax",
            "file_path": "services/dashboard_service.py",
            "new_content": "def get_collection_summary(:\n    return {}\n",
            "hypothesis": "Broken syntax patch test",
        },
        ctx,
    )
    assert status == "success"
    assert "Patch rejected" in res.get("error", "")
    assert "invalid Python syntax" in res.get("error", "")
    assert target.read_text(encoding="utf-8") == original
    assert repo.list_patch_attempts(issue_id=issue["id"], db_path=db_path) == []

    # Truncated rewrite that drops helper functions or imports is also rejected cleanly
    st_trunc, res_trunc = execute_tool(
        "propose_sandbox_patch",
        {
            "branch_name": "fix/truncated",
            "file_path": "services/dashboard_service.py",
            "new_content": "def get_collection_summary(zone=None, rollup_date=None, db_path=None):\n    return {}\n",
            "hypothesis": "Truncated rewrite test",
        },
        ctx,
    )
    assert st_trunc == "success"
    assert "incomplete rewrite" in res_trunc.get("error", "")
    assert target.read_text(encoding="utf-8") == original

    # Valid patch returns targeted test path and default run_sandbox_pytest scopes to matching module tests
    valid_patched = original.replace("status IN ('PAID', 'REFUNDED')", "status = 'PAID'")
    st_ok, res_ok = execute_tool(
        "propose_sandbox_patch",
        {
            "branch_name": "fix/dashboard-paid-only",
            "file_path": "services/dashboard_service.py",
            "new_content": valid_patched,
            "hypothesis": "Only count PAID transactions in dashboard summary and rollups",
        },
        ctx,
    )
    assert st_ok == "success"
    assert "sandbox_app/tests/test_dashboard_service.py" in res_ok["next_step"]
    st_pt, res_pt = execute_tool("run_sandbox_pytest", {}, ctx)
    assert st_pt == "success" and res_pt["passed"] is True
    assert res_pt["test_path"] == "sandbox_app/tests/test_dashboard_service.py"
    assert res_pt["branch_name"] == "fix/dashboard-paid-only"

    # Mock PR succeeds on the tested issue patch even if branch slug varies or summary/test_evidence omitted
    st_pr, res_pr = execute_tool(
        "create_mock_pr",
        {"branch_name": "fix-dashboard-variant", "title": "Fix West Zone dashboard rollup"},
        ctx,
    )
    assert st_pr == "success" and res_pr["pr_number"].startswith("PR-")
    reset_sandbox(restore_code=True)
