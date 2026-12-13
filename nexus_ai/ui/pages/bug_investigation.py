"""3. Bug Investigation Page — Live FinPulse Ops Sandbox, Logs, SQL, API, Diffs, Pytest & Mock PRs."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

from nexus_ai.agent.guardrails import GuardrailViolationError, resolve_sandbox_path, validate_readonly_sql
from nexus_ai.agent.tools import ToolContext, execute_tool
from nexus_ai.config import PROJECT_ROOT, SANDBOX_ROOT
from nexus_ai.db import repositories as repo
from nexus_ai.ui.styles import render_page_banner
from nexus_ai.workflows.hitl import RBACPermissionError, decide_approval
from sandbox_app.api import dispatch_api_request, list_api_endpoints
from sandbox_app.seed_sandbox import SANDBOX_DB_PATH, SANDBOX_LOGS_PATH, reset_sandbox


def render_bug_investigation(active_user: dict) -> None:
    render_page_banner(
        "Bug Investigation & FinPulse Ops Sandbox",
        "Inspect live sandbox transactions, structured logs, APIs, source code, real patch diffs, real pytest execution, and mock PR gates",
    )

    tab_db, tab_logs, tab_api, tab_code, tab_patch = st.tabs(
        [
            "Transactions & DB (Read-Only)",
            "Operational Logs",
            "Live API Inspector",
            "Source Code Viewer",
            "Patches, Pytest & Mock PRs",
        ]
    )

    with tab_db:
        st.subheader("FinPulse Ops Operational Database (`sandbox_ops.db`)")
        preset_sql = st.selectbox(
            "Quick Diagnostic Queries",
            [
                "SELECT id, account_id, zone, amount, status, collected_at FROM collections_payments ORDER BY zone, id",
                "SELECT * FROM daily_rollups ORDER BY zone",
                "SELECT * FROM loan_accounts",
                "SELECT * FROM dialer_call_logs ORDER BY id DESC",
                "SELECT * FROM notification_queue",
            ],
        )
        custom_sql = st.text_area("Read-Only SQL Query (SELECT only — mutations blocked by guardrail)", value=preset_sql, height=75)
        if st.button("Execute Read-Only SQL", type="primary"):
            try:
                safe_sql = validate_readonly_sql(custom_sql)
                conn = sqlite3.connect(f"file:{SANDBOX_DB_PATH.resolve().as_posix()}?mode=ro", uri=True)
                conn.row_factory = sqlite3.Row
                rows = [dict(r) for r in conn.execute(safe_sql).fetchall()]
                conn.close()
                st.success(f"Returned {len(rows)} rows (read-only connection).")
                st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
            except GuardrailViolationError as exc:
                st.error(f"Guardrail Blocked: {exc}")
            except Exception as exc:
                st.error(f"SQL Error: {exc}")

    with tab_logs:
        st.subheader("Structured Sandbox Logs (`sandbox_logs.jsonl`)")
        svc_filter = st.selectbox("Filter by Service", ["all", "dashboard_service", "dialer_service", "billing_service", "export_service"])
        if SANDBOX_LOGS_PATH.exists():
            entries = []
            for line in SANDBOX_LOGS_PATH.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                if svc_filter == "all" or obj.get("service") == svc_filter:
                    entries.append(obj)
            st.dataframe(pd.DataFrame(entries), width="stretch", hide_index=True)
        else:
            st.info("No log file found. Click Reset FinPulse Sandbox in the sidebar.")

    with tab_api:
        st.subheader("Inspect & Test Live FinPulse Ops API Endpoints")
        st.dataframe(pd.DataFrame(list_api_endpoints()), width="stretch", hide_index=True)

        ep_choice = st.selectbox(
            "Select Endpoint to Invoke Live",
            [
                "GET /collections/dashboard",
                "POST /dialer/call",
                "POST /billing/late-fee",
                "GET /exports/collections.csv",
                "GET /health",
            ],
        )
        default_params = {
            "GET /collections/dashboard": '{"zone": "West"}',
            "POST /dialer/call": '{"agent_id": "AGT-101", "customer_id": "CUST-303", "local_hour": 20}',
            "POST /billing/late-fee": '{"account_id": "LN-1001", "days_overdue": 12}',
            "GET /exports/collections.csv": '{"mask_pii": true}',
            "GET /health": "{}",
        }
        raw_params = st.text_area("JSON Parameters", value=default_params[ep_choice], height=70)
        if st.button("Call Sandbox API", type="primary"):
            method, path = ep_choice.split(" ", 1)
            try:
                parsed = json.loads(raw_params or "{}")
                resp = dispatch_api_request(method, path, parsed, db_path=SANDBOX_DB_PATH)
                st.markdown(f"**HTTP Status:** `{resp['status_code']}`")
                st.json(resp["body"])
            except Exception as exc:
                st.error(f"API call failed: {exc}")

    with tab_code:
        st.subheader("Sandbox Source Code & Compliance Config Inspector")
        file_choice = st.selectbox(
            "Inspect File",
            [
                "services/dashboard_service.py",
                "services/dialer_service.py",
                "services/billing_service.py",
                "services/export_service.py",
                "config/compliance_rules.json",
                "api.py",
            ],
        )
        try:
            target = resolve_sandbox_path(file_choice, allow_write=False)
            lang = "json" if file_choice.endswith(".json") else "python"
            st.code(target.read_text(encoding="utf-8"), language=lang, line_numbers=True)
        except Exception as exc:
            st.error(str(exc))

    with tab_patch:
        st.subheader("Real Pytest Execution, Proposed Patches & Mock PRs")
        c_test, c_reset = st.columns([2, 1])
        test_target = c_test.selectbox(
            "Pytest Target",
            [
                "sandbox_app/tests",
                "sandbox_app/tests/test_dashboard_service.py",
                "sandbox_app/tests/test_dialer_service.py",
                "sandbox_app/tests/test_billing_service.py",
                "sandbox_app/tests/test_export_service.py",
            ],
        )
        if c_test.button("Run Real Pytest Suite Now", type="primary"):
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", test_target, "-v", "--tb=short"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode == 0:
                st.success(f"Pytest PASSED (exit code 0) for `{test_target}`")
            else:
                st.error(f"Pytest FAILED (exit code {proc.returncode}) — bugs reproduced or regression detected!")
            st.code(proc.stdout + "\n" + proc.stderr, language="text")

        if c_reset.button("Restore Clean Sandbox Baseline", width="stretch"):
            res = reset_sandbox(restore_code=True)
            st.success(f"Restored: {res['restored_files']}")

        with st.expander("Interactive Patch, Real Pytest & Mock PR Gate Workbench"):
            issues = repo.list_issues()
            if not issues:
                st.info("Create or launch an issue first to attach patch attempts and Mock PRs.")
            else:
                iss_map = {f"{i['issue_key']} — {i['title']}": i["id"] for i in issues}
                sel_iss_label = st.selectbox("Target Issue", list(iss_map.keys()), key="wb_issue")
                sel_iss_id = iss_map[sel_iss_label]
                wb_file = st.selectbox(
                    "Target Sandbox Service File",
                    [
                        "services/dashboard_service.py",
                        "services/billing_service.py",
                        "services/export_service.py",
                    ],
                    key="wb_file",
                )
                wb_branch = st.text_input("Branch Name", value="fix/manual-sandbox-patch", key="wb_branch")
                wb_hyp = st.text_input("Root-Cause Hypothesis", value="Verified via sandbox DB & logs", key="wb_hyp")
                current_src = resolve_sandbox_path(wb_file, allow_write=False).read_text(encoding="utf-8")
                wb_code = st.text_area("Proposed Service Code", value=current_src, height=180, key=f"wb_code_{wb_file}")

                w1, w2, w3 = st.columns(3)
                if w1.button("Propose Patch", key="wb_propose"):
                    ctx = ToolContext(sel_iss_id, sandbox_db_path=SANDBOX_DB_PATH, sandbox_logs_path=SANDBOX_LOGS_PATH)
                    st_p, res_p = execute_tool(
                        "propose_sandbox_patch",
                        {"branch_name": wb_branch, "file_path": wb_file, "new_content": wb_code, "hypothesis": wb_hyp},
                        ctx,
                    )
                    if st_p == "success":
                        st.success(f"Patch #{res_p['attempt_number']} proposed on `{wb_branch}`.")
                        st.rerun()
                    else:
                        st.error(str(res_p))
                if w2.button("Run Pytest for Branch", key="wb_pytest"):
                    ctx = ToolContext(sel_iss_id, sandbox_db_path=SANDBOX_DB_PATH, sandbox_logs_path=SANDBOX_LOGS_PATH)
                    test_map = {
                        "services/dashboard_service.py": "sandbox_app/tests/test_dashboard_service.py",
                        "services/billing_service.py": "sandbox_app/tests/test_billing_service.py",
                        "services/export_service.py": "sandbox_app/tests/test_export_service.py",
                    }
                    _, res_t = execute_tool("run_sandbox_pytest", {"test_path": test_map[wb_file]}, ctx)
                    if res_t["passed"]:
                        st.success("Pytest PASSED!")
                    else:
                        st.error("Pytest FAILED — Mock PR creation remains blocked.")
                    st.rerun()
                if w3.button("Create Mock PR", key="wb_pr", type="primary"):
                    ctx = ToolContext(sel_iss_id, sandbox_db_path=SANDBOX_DB_PATH, sandbox_logs_path=SANDBOX_LOGS_PATH)
                    st_pr, res_pr = execute_tool(
                        "create_mock_pr",
                        {"branch_name": wb_branch, "title": f"Fix {wb_file}", "summary": wb_hyp, "test_evidence": "pytest"},
                        ctx,
                    )
                    if st_pr == "success":
                        st.success(f"Created {res_pr['pr_number']} for Engineer approval!")
                        st.rerun()
                    else:
                        st.error(res_pr.get("reason") or res_pr.get("error"))

        invs = repo.list_investigations()
        if invs:
            with st.expander(f"Investigation Evidence Records ({len(invs)})"):
                for inv in invs[:5]:
                    st.markdown(f"**Status:** `{inv['status']}` | **Hypothesis:** {inv.get('root_cause_hypothesis') or 'Pending'}")
                    st.caption(f"DB queries: {len(inv['db_findings'])} | Log hits: {len(inv['log_findings'])} | Files inspected: {len(inv['code_findings'])}")

        st.divider()
        st.markdown("### Recorded Patch Attempts & Mock Pull Requests")
        patches = repo.list_patch_attempts()
        if not patches:
            st.info("No autonomous patches proposed yet. Run Scenario 1 or Scenario 5 in AI Assistant.")
        else:
            for p in patches:
                test_badge = "PASS" if p["test_passed"] == 1 else ("FAIL" if p["test_passed"] == 0 else "NOT RUN")
                with st.expander(
                    f"Attempt #{p['attempt_number']} | Branch `{p['branch_name']}` | {p['file_path']} | Tests: {test_badge} | PR: {p['pr_number'] or 'Blocked/None'} ({p['pr_status']})",
                    expanded=True,
                ):
                    st.markdown(f"**Hypothesis:** {p['hypothesis']}")
                    st.code(p["diff_content"], language="diff")
                    if p.get("test_output"):
                        st.markdown("**Pytest Output:**")
                        st.code(p["test_output"], language="text")

                    # Show linked pending merge_pr approval if any
                    approvals = [a for a in repo.list_approvals(status="pending", issue_id=p["issue_id"]) if a["target_id"] == p["id"]]
                    for app in approvals:
                        st.warning(f"Pending Engineer Approval: {app['summary']}")
                        note = st.text_input("Review Note", key=f"pr_note_{app['id']}")
                        b1, b2 = st.columns(2)
                        if b1.button("Approve Mock PR (Staging Only)", key=f"app_pr_{app['id']}", type="primary"):
                            try:
                                decide_approval(app["id"], "approved", active_user, notes=note)
                                st.success("Mock PR approved! Issue moved to pending_validation.")
                                st.rerun()
                            except RBACPermissionError as exc:
                                st.error(str(exc))
                        if b2.button("Reject Mock PR", key=f"rej_pr_{app['id']}"):
                            try:
                                decide_approval(app["id"], "rejected", active_user, notes=note or "Needs revision")
                                st.warning("Mock PR rejected and feedback saved to KB.")
                                st.rerun()
                            except RBACPermissionError as exc:
                                st.error(str(exc))
