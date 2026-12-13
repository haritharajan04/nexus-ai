"""4. PRD Generator Page — Versioned Editable PRDs & Stakeholder Conflict Resolution."""

from __future__ import annotations

import streamlit as st

from nexus_ai.db import repositories as repo
from nexus_ai.ui.styles import render_page_banner
from nexus_ai.workflows.hitl import (
    RBACPermissionError,
    decide_approval,
    resolve_prd_conflict,
    save_human_prd_edit,
)


def render_prd_generator(active_user: dict) -> None:
    render_page_banner(
        "PRD Generator & Stakeholder Conflict Studio",
        "Versioned, editable Product Requirements Documents with acceptance criteria, success metrics, and conflict blocking",
    )

    issues = repo.list_issues()
    if not issues:
        st.info("No issues exist yet. Launch Scenario 2 or Scenario 4 from Overview first.")
        return

    issue_map = {f"{i['issue_key']} — {i['title']} ({i['current_classification']})": i["id"] for i in issues}
    labels = list(issue_map.keys())
    default_idx = 0
    if st.session_state.get("selected_issue_id"):
        for idx, val in enumerate(issue_map.values()):
            if val == st.session_state["selected_issue_id"]:
                default_idx = idx
                break

    chosen = st.selectbox("Select Issue for PRD", labels, index=default_idx)
    issue_id = issue_map[chosen]
    st.session_state["selected_issue_id"] = issue_id

    prd = repo.get_prd_for_issue(issue_id)
    conflicts = repo.list_prd_conflicts(issue_id)

    # Open Conflicts Alert & Side-by-Side Resolver (Scenario 4)
    open_conflicts = [c for c in conflicts if c["status"] == "open"]
    if open_conflicts:
        st.error(f"{len(open_conflicts)} Open Stakeholder Conflict(s) Detected — Silent PRD Overwrite Blocked!")
        for c in open_conflicts:
            with st.container(border=True):
                st.markdown(f"### Conflict in Section: `{c['section_key']}`")
                col_a, col_b = st.columns(2)
                with col_a:
                    st.info(f"**Existing Decision ({c['existing_stakeholder']})**\n\n{c['existing_decision']}")
                with col_b:
                    st.warning(f"**Conflicting Requirement ({c['conflicting_stakeholder']})**\n\n{c['conflicting_requirement']}")
                st.caption(f"AI Analysis: {c['ai_analysis']}")

                resolution = st.text_input(
                    "PM / Admin Resolution Decision",
                    value="Mask customer phone numbers (last 4 digits) & exclude personal email in standard CSV; require Admin audit token for unmasked export.",
                    key=f"res_input_{c['id']}",
                )
                if st.button("Resolve Conflict & Publish PRD v+1", key=f"resolve_{c['id']}", type="primary"):
                    try:
                        resolve_prd_conflict(c["id"], active_user, resolution)
                        st.success("Conflict resolved and new PRD version published preserving provenance!")
                        st.rerun()
                    except RBACPermissionError as exc:
                        st.error(str(exc))

    # Editable PRD Studio
    if not prd:
        st.info("No PRD generated for this issue yet. You can ask the AI Assistant to draft one, or author PRD v1 below.")
        latest_ver = {
            "version_number": 0,
            "sections": {
                "problem_statement": "",
                "affected_users": "",
                "proposed_solution": "",
                "alternatives_considered": "",
                "edge_cases": "",
                "dependencies": "",
                "unanswered_questions": "",
            },
            "acceptance_criteria": [],
            "success_metrics": [],
            "agreed_decisions": [],
            "authored_by": "human",
            "change_summary": "Initial manual draft",
        }
        prd_title_default = repo.get_issue(issue_id)["title"]
    else:
        versions = prd["versions"]
        ver_labels = [f"v{v['version_number']} — {v['change_summary']} ({v['authored_by']})" for v in versions]
        chosen_ver_label = st.selectbox("Select PRD Version to Inspect / Edit", ver_labels)
        latest_ver = versions[ver_labels.index(chosen_ver_label)]
        prd_title_default = prd["title"]
        st.markdown(f"**PRD Status:** `{prd['status']}` | **Current Latest Version:** `v{prd['current_version']}`")

        # Pending Sign-off Gate
        pending_signoffs = [
            a for a in repo.list_approvals(status="pending", issue_id=issue_id) if a["approval_type"] == "signoff_prd"
        ]
        for app in pending_signoffs:
            with st.container(border=True):
                st.warning(f"Pending PM Sign-off: {app['summary']}")
                note = st.text_input("PM Sign-off Notes", key=f"prd_note_{app['id']}")
                b1, b2 = st.columns(2)
                if b1.button("Approve PRD & Generate Engineering Task", key=f"app_prd_{app['id']}", type="primary"):
                    try:
                        decide_approval(app["id"], "approved", active_user, notes=note)
                        st.success("PRD approved and engineering task created!")
                        st.rerun()
                    except RBACPermissionError as exc:
                        st.error(str(exc))
                if b2.button("Request PRD Revisions", key=f"rej_prd_{app['id']}"):
                    try:
                        decide_approval(app["id"], "rejected", active_user, notes=note or "Needs clarification")
                        st.warning("PRD returned to draft and feedback saved to KB.")
                        st.rerun()
                    except RBACPermissionError as exc:
                        st.error(str(exc))

    secs = latest_ver["sections"]
    with st.form(key=f"edit_prd_form_{issue_id}_{latest_ver['version_number']}"):
        st.subheader("Editable PRD Specification")
        title_in = st.text_input("PRD Title", value=prd_title_default)
        problem_in = st.text_area("Problem Statement", value=secs.get("problem_statement", ""), height=80)
        users_in = st.text_input("Affected Users & Personas", value=secs.get("affected_users", ""))
        solution_in = st.text_area("Proposed Solution", value=secs.get("proposed_solution", ""), height=90)
        alt_in = st.text_area("Alternatives Considered", value=secs.get("alternatives_considered", ""), height=70)
        edge_in = st.text_area("Edge Cases & Compliance Constraints", value=secs.get("edge_cases", ""), height=80)
        dep_in = st.text_input("Dependencies", value=secs.get("dependencies", ""))
        unans_in = st.text_input("Unanswered Questions", value=secs.get("unanswered_questions", ""))

        ac_text = st.text_area(
            "Acceptance Criteria (one per line)",
            value="\n".join(latest_ver.get("acceptance_criteria", [])),
            height=90,
        )
        metrics_text = st.text_area(
            "Success Metrics (one per line)",
            value="\n".join(latest_ver.get("success_metrics", [])),
            height=70,
        )
        change_note = st.text_input("Version Change Summary", value="Refined PRD in PRD Generator Studio")

        if st.form_submit_button("Save as New Immutable PRD Version", type="primary"):
            save_human_prd_edit(
                issue_id=issue_id,
                editor_user=active_user,
                title=title_in.strip() or prd_title_default,
                sections={
                    "problem_statement": problem_in,
                    "affected_users": users_in,
                    "proposed_solution": solution_in,
                    "alternatives_considered": alt_in,
                    "edge_cases": edge_in,
                    "dependencies": dep_in,
                    "unanswered_questions": unans_in,
                },
                acceptance_criteria=[ln.strip() for ln in ac_text.splitlines() if ln.strip()],
                success_metrics=[ln.strip() for ln in metrics_text.splitlines() if ln.strip()],
                change_summary=change_note,
            )
            st.success("Saved new PRD version!")
            st.rerun()

    if latest_ver.get("agreed_decisions"):
        st.subheader("Locked Stakeholder Decisions (Provenance)")
        st.json(latest_ver["agreed_decisions"])
