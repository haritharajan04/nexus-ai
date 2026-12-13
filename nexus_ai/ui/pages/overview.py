"""1. Overview Page — Enterprise KPIs, Mandatory Scenario Launchers, and Issue Queue."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from nexus_ai.db import repositories as repo
from nexus_ai.ui.styles import render_page_banner
from nexus_ai.workflows.scenarios import MANDATORY_SCENARIOS, launch_scenario_issue


def render_overview(active_user: dict) -> None:
    render_page_banner(
        "Nexus AI — Enterprise Operations Overview",
        "End-to-end Autonomous Product & Engineering Control Plane for FinPulse Ops Banking Collections",
    )

    metrics = repo.get_overview_metrics()
    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.metric("Total Issues", metrics["total_issues"])
    c2.metric("Resolved / Validating", metrics["resolved_or_validated"])
    c3.metric("Escalated", metrics["escalated"])
    c4.metric("Pending Approvals", metrics["pending_approvals"])
    c5.metric("Open PRD Conflicts", metrics["open_conflicts"])
    c6.metric("Agent Spend (USD)", f"${metrics['total_cost_usd']:.4f}", delta=f"{metrics['avg_latency_ms']} ms avg")

    st.divider()
    st.subheader("Five Mandatory Demonstration Scenarios (One-Click Launch)")
    st.caption(
        "Launch any scenario to initialize persistent state in SQLite and jump directly into the AI Assistant."
    )

    cols = st.columns(5)
    for col, scenario in zip(cols, MANDATORY_SCENARIOS):
        with col:
            with st.container(border=True):
                st.markdown(f"**{scenario['name']}**")
                st.caption(scenario["badge"])
                st.markdown(f"Prompt: *\"{scenario['initial_prompt']}\"*")
                if st.button("Launch Scenario", key=f"launch_{scenario['key']}", width="stretch"):
                    issue = launch_scenario_issue(scenario["key"])
                    st.session_state["selected_issue_id"] = issue["id"]
                    st.session_state["suggested_followup"] = scenario["suggested_followup"]
                    st.session_state["current_page"] = "AI Assistant"
                    st.rerun()

    st.divider()
    st.subheader("Active Issue Queue")
    f1, f2, f3 = st.columns([2, 1, 1])
    search_text = f1.text_input("Search issues", placeholder="Filter by key, title, or prompt...")
    status_filter = f2.selectbox(
        "Status",
        [
            "all",
            "gathering_context",
            "investigating",
            "awaiting_approval",
            "in_progress",
            "resolved_autonomously",
            "escalated",
            "pending_validation",
            "closed",
            "reopened",
        ],
        key="overview_status_filter",
    )
    class_filter = f3.selectbox(
        "Classification",
        ["all", "unclassified", "bug", "new_feature", "enhancement", "config_or_ops", "duplicate"],
        key="overview_class_filter",
    )

    issues = repo.list_issues(status=status_filter, classification=class_filter, search=search_text or None)
    if not issues:
        st.info("No issues yet. Launch one of the 5 Mandatory Scenarios above or submit a new request in AI Assistant.")
    else:
        df = pd.DataFrame(
            [
                {
                    "Key": i["issue_key"],
                    "Title": i["title"],
                    "Classification": i["current_classification"],
                    "Confidence": f"{float(i['classification_confidence'] or 0):.2f}",
                    "Status": i["status"],
                    "Priority": i["priority"],
                    "Requester": i["requester_name"],
                    "Updated": i["updated_at"][:19],
                }
                for i in issues
            ]
        )
        st.dataframe(df, width="stretch", hide_index=True)

        open_col1, open_col2 = st.columns([3, 1])
        issue_choices = {f"{i['issue_key']} — {i['title']} ({i['status']})": i["id"] for i in issues}
        chosen = open_col1.selectbox("Open Issue in AI Assistant", list(issue_choices.keys()))
        if open_col2.button("Open Issue", width="stretch"):
            st.session_state["selected_issue_id"] = issue_choices[chosen]
            st.session_state["current_page"] = "AI Assistant"
            st.rerun()

    st.divider()
    st.subheader("Pending Human-in-the-Loop (HITL) Approvals")
    pending = repo.list_approvals(status="pending")
    if not pending:
        st.caption("No pending approval gates right now.")
    else:
        for app in pending[:5]:
            st.warning(
                f"**{app['issue_key']}** | `{app['approval_type']}` (Requires `{app['required_role'].upper()}`) — {app['summary']}"
            )
