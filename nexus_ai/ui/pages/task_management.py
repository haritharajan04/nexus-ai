"""5. Task Management Page — Engineering Tasks, HITL Approval Queue, Follow-ups & Audit History."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from nexus_ai.db import repositories as repo
from nexus_ai.ui.styles import render_page_banner
from nexus_ai.workflows.hitl import RBACPermissionError, decide_approval, run_followup_sweep, update_task_and_sync_issue


def render_task_management(active_user: dict) -> None:
    render_page_banner(
        "Task Management, HITL Approvals & Audit History",
        "Track engineering tasks, blockers, role-gated approvals, automated follow-ups, and immutable audit logs",
    )

    tab_tasks, tab_approvals, tab_followups, tab_audit = st.tabs(
        ["Engineering Tasks", "HITL Approval Queue", "Follow-ups & Nudges", "Audit History"]
    )

    with tab_tasks:
        tasks = repo.list_engineering_tasks()
        issues = repo.list_issues()

        with st.expander("Create Manual Engineering Task"):
            if not issues:
                st.info("Create an issue first before attaching engineering tasks.")
            else:
                issue_opts = {f"{i['issue_key']} — {i['title']}": i["id"] for i in issues}
                sel_issue = st.selectbox("Linked Issue", list(issue_opts.keys()))
                t_title = st.text_input("Task Title")
                t_desc = st.text_area("Description", height=70)
                c1, c2 = st.columns(2)
                t_type = c1.selectbox("Type", ["feature_task", "bug_escalation", "config_change"])
                t_prio = c2.selectbox("Priority", ["medium", "high", "critical", "low"])
                t_blockers = st.text_input("Blockers (comma-separated, optional)")
                if st.button("Add Engineering Task", type="primary") and t_title.strip():
                    repo.create_engineering_task(
                        issue_id=issue_opts[sel_issue],
                        title=t_title.strip(),
                        description=t_desc.strip() or t_title.strip(),
                        task_type=t_type,
                        priority=t_prio,
                        blockers=[b.strip() for b in t_blockers.split(",") if b.strip()],
                    )
                    st.success("Task created!")
                    st.rerun()

        if not tasks:
            st.info("No engineering tasks created yet.")
        else:
            df = pd.DataFrame(
                [
                    {
                        "Key": t["task_key"],
                        "Issue": t["issue_key"],
                        "Title": t["title"],
                        "Type": t["task_type"],
                        "Priority": t["priority"],
                        "Status": t["status"],
                        "Assignee": t.get("assignee_name") or "Unassigned",
                        "Blockers": ", ".join(t.get("blockers", [])),
                    }
                    for t in tasks
                ]
            )
            st.dataframe(df, width="stretch", hide_index=True)

            st.markdown("### Update Task Status")
            task_map = {f"{t['task_key']} — {t['title']} ({t['status']})": t for t in tasks}
            chosen_t = st.selectbox("Select Task", list(task_map.keys()))
            target_t = task_map[chosen_t]
            new_status = st.selectbox(
                "New Status",
                ["todo", "in_progress", "blocked", "in_review", "done", "reopened"],
                index=["todo", "in_progress", "blocked", "in_review", "done", "reopened"].index(target_t["status"]),
            )
            if st.button("Update Task"):
                sync_res = update_task_and_sync_issue(target_t["id"], new_status, active_user)
                if sync_res["issue_moved_to_pending_validation"]:
                    st.success(f"{target_t['task_key']} marked done — all tasks complete! Issue moved to pending_validation.")
                else:
                    st.success(f"{target_t['task_key']} updated to {new_status}")
                st.rerun()

    with tab_approvals:
        st.subheader(f"Approval Queue (Signed in as `{active_user['full_name']}` / `{active_user['role'].upper()}`)")
        filter_st = st.selectbox("Filter Approvals", ["pending", "all", "approved", "rejected"])
        apps = repo.list_approvals(status=filter_st)
        if not apps:
            st.info("No matching approvals.")
        else:
            for app in apps:
                with st.container(border=True):
                    st.markdown(
                        f"**{app['issue_key']}** | `{app['approval_type']}` | Required Role: `{app['required_role'].upper()}` | Status: `{app['status'].upper()}`"
                    )
                    st.write(app["summary"])
                    if app["status"] == "pending":
                        notes = st.text_input("Decision Notes", key=f"tm_note_{app['id']}")
                        b1, b2 = st.columns(2)
                        if b1.button("Approve", key=f"tm_app_{app['id']}", type="primary"):
                            try:
                                decide_approval(app["id"], "approved", active_user, notes=notes)
                                st.success("Approved!")
                                st.rerun()
                            except RBACPermissionError as exc:
                                st.error(str(exc))
                        if b2.button("Reject", key=f"tm_rej_{app['id']}"):
                            try:
                                decide_approval(app["id"], "rejected", active_user, notes=notes or "Rejected by reviewer")
                                st.warning("Rejected!")
                                st.rerun()
                            except RBACPermissionError as exc:
                                st.error(str(exc))
                    else:
                        st.caption(f"Decided by {app.get('decided_by_name') or 'System'} at {app.get('decided_at', '')[:19]} | Notes: {app.get('decision_notes')}")

    with tab_followups:
        if st.button("Run Follow-Up Sweep Now", type="primary"):
            created = run_followup_sweep()
            st.success(f"Follow-up sweep completed: {len(created)} new follow-up(s) dispatched.")
        followups = repo.list_followups()
        if not followups:
            st.info("No follow-ups recorded yet.")
        else:
            st.dataframe(pd.DataFrame(followups), width="stretch", hide_index=True)

    with tab_audit:
        st.subheader("Immutable System & AI Audit Trail")
        logs = repo.list_audit_logs(limit=150)
        if not logs:
            st.info("No audit entries yet.")
        else:
            df_audit = pd.DataFrame(
                [
                    {
                        "Timestamp": l["created_at"][:19],
                        "Actor": l["actor_type"],
                        "Action": l["action"],
                        "Issue ID": (l["issue_id"] or "")[:8],
                        "Details": str(l["details"])[:160],
                    }
                    for l in logs
                ]
            )
            st.dataframe(df_audit, width="stretch", hide_index=True)
