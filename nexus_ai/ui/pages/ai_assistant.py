"""2. AI Assistant Page — Contextual Intake, Persistent Memory, Tool Calling & Classification."""

from __future__ import annotations

import json
import streamlit as st

from nexus_ai.agent.orchestrator import run_agent_turn
from nexus_ai.db import repositories as repo
from nexus_ai.llm.openai_client import LLMConnectionError, OpenAIConfigError
from nexus_ai.ui.styles import classification_badge, render_page_banner
from nexus_ai.workflows.hitl import validate_issue_resolution


def _run_agent_with_progress(**kwargs) -> dict:
    """Execute one agent turn while displaying live step/tool progress in Streamlit."""
    with st.status("Nexus AI working...", expanded=True) as status_box:
        def _on_progress(phase: str, info: dict) -> None:
            if phase == "llm_start":
                status_box.update(
                    label=f"Step {info['iteration']}/{info['max_iterations']}: Reasoning with {info['model']}...",
                    state="running",
                )
            elif phase == "tool_start":
                tag = " (cached)" if info.get("cached") else ""
                status_box.write(f"Running `{info['tool']}`{tag}...")
                status_box.update(label=f"Executing {info['tool']}{tag}...", state="running")
            elif phase == "tool_done":
                status_box.write(f"• `{info['tool']}` -> `{info['status']}` (`{info['duration_ms']} ms`)")
            elif phase == "complete":
                secs = info.get("latency_ms", 0) / 1000.0
                status_box.update(label=f"Completed in {secs:.1f}s", state="complete", expanded=False)

        return run_agent_turn(progress_callback=_on_progress, **kwargs)


def render_ai_assistant(active_user: dict) -> None:
    render_page_banner(
        "AI Assistant — Contextual Intake & Autonomous Investigation",
        "Natural-language problem intake with persistent multi-stakeholder memory, 5-way LLM classification, and real tool calling",
    )

    api_key = st.session_state.get("api_key_override") or None
    provider_override = st.session_state.get("llm_provider_override") or None
    issues = repo.list_issues()

    top_left, top_right = st.columns([2, 1])
    with top_left:
        with st.expander("Start a New Natural-Language Request (No Rigid Forms)", expanded=not bool(issues)):
            new_title = st.text_input("Short Title", placeholder="e.g., West Zone collection dashboard mismatch")
            new_prompt = st.text_area(
                "Describe the problem or feature request in natural language",
                placeholder="e.g., The collection dashboard is showing incorrect numbers...",
                height=90,
            )
            new_priority = st.selectbox("Priority", ["medium", "high", "critical", "low"])
            col_a, col_b = st.columns(2)
            create_only = col_a.button("Create Issue", width="stretch")
            create_and_run = col_b.button("Create & Run AI Agent", type="primary", width="stretch")

            if (create_only or create_and_run) and new_prompt.strip():
                title_val = new_title.strip() or new_prompt.strip()[:60]
                created = repo.create_issue(
                    title=title_val,
                    initial_prompt=new_prompt.strip(),
                    requester_id=active_user["id"],
                    priority=new_priority,
                )
                st.session_state["selected_issue_id"] = created["id"]
                if create_and_run:
                    try:
                        _run_agent_with_progress(
                            issue_id=created["id"],
                            user_message=new_prompt.strip(),
                            persist_user_message=False,
                            api_key=api_key,
                            provider_override=provider_override,
                        )
                        st.rerun()
                    except (OpenAIConfigError, LLMConnectionError) as exc:
                        st.error(str(exc))
                    except Exception as exc:
                        st.error(f"Agent execution failed: {exc}")
                else:
                    st.rerun()

    if not issues:
        st.info("Create an issue above or launch one of the 5 Mandatory Scenarios from the Overview page.")
        return

    issue_map = {f"{i['issue_key']} — {i['title']} [{i['status']}]": i["id"] for i in issues}
    labels = list(issue_map.keys())
    selected_idx = 0
    if st.session_state.get("selected_issue_id"):
        for idx, val in enumerate(issue_map.values()):
            if val == st.session_state["selected_issue_id"]:
                selected_idx = idx
                break

    with top_right:
        chosen_label = st.selectbox("Active Issue Thread", labels, index=selected_idx)
        issue_id = issue_map[chosen_label]
        st.session_state["selected_issue_id"] = issue_id

    issue = repo.get_issue(issue_id)
    if not issue:
        return

    # Issue Status Header
    st.markdown(
        f"**{issue['issue_key']}** | {classification_badge(issue['current_classification'])} "
        f"| Confidence: `{float(issue['classification_confidence'] or 0):.2f}` "
        f"| Status: `{issue['status']}` | Reopens: `{issue['reopen_count']}`",
        unsafe_allow_html=True,
    )

    # Requester Fix Validation Banner (when pending_validation or resolved_autonomously)
    if issue["status"] in ("pending_validation", "resolved_autonomously"):
        with st.container(border=True):
            st.markdown("### Fix Validation Gate (Requester Sign-off)")
            val_notes = st.text_input("Validation notes", placeholder="Confirmed West Zone totals now match settlement reports.")
            vc1, vc2 = st.columns(2)
            if vc1.button("Confirm Fixed & Close Issue", type="primary", width="stretch"):
                validate_issue_resolution(issue["id"], active_user, confirmed_fixed=True, notes=val_notes)
                st.success("Issue validated and closed.")
                st.rerun()
            if vc2.button("Reopen Issue (Problem Persists)", width="stretch"):
                validate_issue_resolution(issue["id"], active_user, confirmed_fixed=False, notes=val_notes)
                st.warning("Issue reopened with requester feedback.")
                st.rerun()

    left_pane, right_pane = st.columns([1.25, 1.0])

    with left_pane:
        st.subheader("Persistent Multi-Stakeholder Conversation")
        messages = repo.list_messages(issue["id"])
        for msg in messages:
            role_view = "assistant" if msg["sender_type"] == "assistant" else "user"
            with st.chat_message(role_view):
                st.caption(f"{msg.get('sender_label') or msg['sender_type']} • {msg['created_at'][:19]}")
                st.markdown(msg["content"])

        # Stakeholder selector for Scenario 4 multi-stakeholder simulation
        users = repo.list_users()
        stakeholder_map = {f"{u['full_name']} ({u['role'].upper()})": u for u in users}
        speaker_label = st.selectbox(
            "Posting as Stakeholder",
            list(stakeholder_map.keys()),
            index=next((idx for idx, u in enumerate(users) if u["id"] == active_user["id"]), 0),
        )
        speaker = stakeholder_map[speaker_label]
        sender_type = "user" if speaker["id"] == issue["requester_id"] else "stakeholder"

        suggested = st.session_state.get("suggested_followup", "")
        reply_key = f"reply_box_{issue['id']}"
        if st.session_state.pop("clear_reply_box", False):
            st.session_state[reply_key] = ""
        elif st.session_state.pop("apply_suggested_followup", False) and suggested:
            st.session_state[reply_key] = suggested
        user_reply = st.text_area(
            "Reply or add stakeholder input",
            height=90,
            key=reply_key,
        )
        b1, b2, b3, b4 = st.columns([1.8, 1.3, 1.3, 1.3])
        if b1.button("Send & Run AI Agent", type="primary", width="stretch") and user_reply.strip():
            try:
                _run_agent_with_progress(
                    issue_id=issue["id"],
                    user_message=user_reply.strip(),
                    sender_user_id=speaker["id"],
                    sender_type=sender_type,
                    sender_label=speaker_label,
                    persist_user_message=True,
                    api_key=api_key,
                    provider_override=provider_override,
                )
                st.session_state["clear_reply_box"] = True
                st.rerun()
            except (OpenAIConfigError, LLMConnectionError) as exc:
                st.warning(f"Message saved to persistent memory, but AI turn failed: {exc}")
            except Exception as exc:
                st.error(f"Agent error: {exc}")

        if b2.button("Post Message Only", width="stretch") and user_reply.strip():
            repo.add_message(
                issue_id=issue["id"],
                sender_type=sender_type,
                content=user_reply.strip(),
                sender_user_id=speaker["id"],
                sender_label=speaker_label,
            )
            st.session_state["clear_reply_box"] = True
            st.rerun()

        if b3.button("Run Agent on Last Message", width="stretch"):
            last_user_msgs = [m for m in messages if m["sender_type"] in ("user", "stakeholder")]
            prompt_text = last_user_msgs[-1]["content"] if last_user_msgs else issue["initial_prompt"]
            try:
                _run_agent_with_progress(
                    issue_id=issue["id"],
                    user_message=prompt_text,
                    persist_user_message=False,
                    api_key=api_key,
                    provider_override=provider_override,
                )
                st.rerun()
            except (OpenAIConfigError, LLMConnectionError) as exc:
                st.error(str(exc))
            except Exception as exc:
                st.error(f"Agent error: {exc}")

        if suggested and b4.button("Load Scenario Follow-up", width="stretch"):
            st.session_state["apply_suggested_followup"] = True
            st.rerun()

    with right_pane:
        tab_cls, tab_trace, tab_artifacts = st.tabs(
            ["Classification History", "Agent Tool Trace", "Linked Artifacts"]
        )

        with tab_cls:
            if issue.get("duplicate_of_issue_id"):
                dup_target = repo.get_issue(issue["duplicate_of_issue_id"])
                if dup_target:
                    st.info(f"Marked as duplicate of **{dup_target['issue_key']}** ({dup_target['title']})")
            hist = repo.list_classification_history(issue["id"])
            if not hist:
                st.caption("No classification recorded yet.")
            else:
                for h in hist:
                    prev = h["previous_classification"] or "unclassified"
                    with st.container(border=True):
                        st.markdown(f"**{prev} → {h['new_classification']}** (`conf={h['confidence']:.2f}` • `{h['changed_by']}`)")
                        st.write(h["rationale"])
                        if h["evidence"]:
                            st.caption("Evidence: " + ", ".join(str(e) for e in h["evidence"]))

            if active_user["role"] in ("pm", "engineer", "admin"):
                with st.expander("Manual Classification Override (Human-in-the-Loop)"):
                    ovr_cat = st.selectbox(
                        "Override Category",
                        ["bug", "new_feature", "enhancement", "config_or_ops", "duplicate"],
                        key=f"ovr_cat_{issue['id']}",
                    )
                    ovr_reason = st.text_input("Override Rationale (saved to AI Feedback KB)", key=f"ovr_rsn_{issue['id']}")
                    if st.button("Apply Classification Override", key=f"ovr_btn_{issue['id']}") and ovr_reason.strip():
                        repo.record_classification(
                            issue_id=issue["id"],
                            new_classification=ovr_cat,
                            confidence=1.0,
                            rationale=ovr_reason.strip(),
                            evidence=["Human RBAC override"],
                            changed_by="human_override",
                            actor_user_id=active_user["id"],
                        )
                        repo.create_knowledge_item(
                            item_type="ai_correction",
                            title=f"Classification Override on {issue['issue_key']} -> {ovr_cat}",
                            content=ovr_reason.strip(),
                            tags=["ai_correction", ovr_cat],
                            source_issue_id=issue["id"],
                            created_by=active_user["id"],
                        )
                        st.success("Classification overridden and correction saved to Knowledge Base.")
                        st.rerun()

        with tab_trace:
            runs = repo.list_agent_runs_with_tools(issue["id"])
            if not runs:
                st.caption("No AI agent runs recorded yet for this issue.")
            else:
                for r in runs:
                    with st.expander(
                        f"Run {r['id'][:8]} | {r['model_used']} | {r['status']} | ${r['estimated_cost_usd']:.5f} | {r['latency_ms']} ms",
                        expanded=True,
                    ):
                        st.caption(
                            f"Tokens: {r['prompt_tokens']} prompt + {r['completion_tokens']} completion | Steps: {r['iterations']}"
                        )
                        if r.get("error_message"):
                            st.error(r["error_message"])
                        for tc in r["tool_calls"]:
                            icon = "PASS" if tc["status"] == "success" else ("BLOCKED" if tc["status"] == "blocked_by_guardrail" else "ERR")
                            st.markdown(f"**Step {tc['step_index']}: `{tc['tool_name']}`** [{icon}] ({tc['duration_ms']} ms)")
                            st.code(json.dumps(tc["arguments"], indent=2), language="json")
                            st.json(tc["result_summary"])

        with tab_artifacts:
            invs = repo.list_investigations(issue["id"])
            patches = repo.list_patch_attempts(issue["id"])
            prd = repo.get_prd_for_issue(issue["id"])
            tasks = repo.list_engineering_tasks(issue["id"])
            st.markdown(f"- **Investigations:** {len(invs)}")
            st.markdown(f"- **Patch Attempts / Mock PRs:** {len(patches)}")
            st.markdown(f"- **PRD:** {'v' + str(prd['current_version']) + ' (' + prd['status'] + ')' if prd else 'None'}")
            st.markdown(f"- **Engineering Tasks:** {len(tasks)}")
            if st.button("Inspect in Bug Investigation", width="stretch"):
                st.session_state["current_page"] = "Bug Investigation"
                st.rerun()
            if prd and st.button("Open in PRD Generator", width="stretch"):
                st.session_state["current_page"] = "PRD Generator"
                st.rerun()
