"""Tests for Scenario 2: Ambiguous requirement discovery -> complete editable PRD -> PM sign-off -> tasks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest

from nexus_ai.agent.orchestrator import run_agent_turn
from nexus_ai.db import repositories as repo
from nexus_ai.db.seed import seed_all
from nexus_ai.workflows.scenarios import launch_scenario_issue
from sandbox_app.seed_sandbox import seed_sandbox_db


class _Scenario2PMMockLLM:
    """Simulates a Senior PM AI agent: challenges vague Turn 1, generates complete PRD on Turn 2."""

    def __init__(self) -> None:
        self.calls = 0

    def chat_completion(self, messages, tools=None, model=None, temperature=0.2):
        self.calls += 1

        # Turn 1: Ambiguous request -> search KB first, then ask targeted discovery questions
        if self.calls == 1:
            return {
                "model": "mock-gpt-4o",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_kb_1",
                        "name": "search_knowledge",
                        "arguments_raw": json.dumps({"query": "agent productivity dialer wrap_up crm", "top_k": 3}),
                    }
                ],
                "prompt_tokens": 310,
                "completion_tokens": 25,
                "estimated_cost_usd": 0.0010,
                "latency_ms": 80,
            }

        if self.calls == 2:
            return {
                "model": "mock-gpt-4o",
                "content": (
                    "Before proposing an AI solution, I checked our Dialer v2 docs and need to clarify three points: "
                    "(1) Which stage hurts productivity most today—pre-call prep, live call guidance, or post-call wrap-up? "
                    "(2) What KPI defines success (e.g., AHT reduction, calls/hour, or recovery rate)? "
                    "(3) Would workflow automation (inline payment timeline) plus AI wrap-up summarization solve the root bottleneck?"
                ),
                "tool_calls": [],
                "prompt_tokens": 410,
                "completion_tokens": 75,
                "estimated_cost_usd": 0.0018,
                "latency_ms": 100,
            }

        # Turn 2: User provided concrete bottleneck + 40% target -> classify & generate complete PRD v1
        if self.calls == 3:
            return {
                "model": "mock-gpt-4o",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_cls_2",
                        "name": "classify_issue",
                        "arguments_raw": json.dumps(
                            {
                                "category": "new_feature",
                                "confidence": 0.95,
                                "rationale": "New AI call-wrap-up summarizer and inline CRM payment timeline capability.",
                                "evidence": ["Dialer v2 CRM doc", "4-minute post-call wrap-up bottleneck"],
                            }
                        ),
                    },
                    {
                        "id": "call_prd_2",
                        "name": "generate_or_update_prd",
                        "arguments_raw": json.dumps(
                            {
                                "title": "AI Post-Call Wrap-Up Summarizer & Inline Payment Timeline",
                                "problem_statement": (
                                    "Collections agents spend ~4 minutes after every call manually summarizing notes "
                                    "and switching across 3 CRM/payment screens, inflating Average Handle Time (AHT)."
                                ),
                                "affected_users": "Collections Agents, Floor Supervisors, Quality Assurance Auditors",
                                "proposed_solution": (
                                    "1) Generate a structured post-call summary draft from call transcript with disposition tags. "
                                    "2) Embed a unified inline payment timeline panel inside Dialer v2 wrap-up screen. "
                                    "3) Require 1-click agent review/edit before saving to CRM."
                                ),
                                "alternatives_considered": (
                                    "A) Free-form AI chatbot (rejected: high hallucination risk & slower than structured panel). "
                                    "B) Static disposition templates without AI summary (insufficient time savings)."
                                ),
                                "edge_cases": (
                                    "1) PII redaction before LLM summarization. "
                                    "2) Fallback to manual template if transcript confidence < 0.75 or API timeout. "
                                    "3) Compliance disclaimers must never be altered."
                                ),
                                "dependencies": "FinPulse Dialer v2 transcript webhook, CRM disposition API, PII redaction filter",
                                "unanswered_questions": "Confirm retention window (90 vs 180 days) for raw call transcripts with Legal.",
                                "acceptance_criteria": [
                                    "Draft wrap-up summary is generated within 5 seconds of call end.",
                                    "Agents can edit every field of the generated summary before CRM commit.",
                                    "Last 5 payments and promise-to-pay dates render inline without opening extra tabs.",
                                    "Zero unmasked card/account numbers appear in LLM prompts or saved summaries.",
                                ],
                                "success_metrics": [
                                    "Reduce average post-call wrap-up time by >= 40% (from 240s to <= 144s).",
                                    "Maintain >= 95% disposition audit accuracy.",
                                    ">= 85% agent adoption within 30 days of rollout.",
                                ],
                                "agreed_decisions": [
                                    {
                                        "stakeholder": "Priya Sharma (Operations Lead)",
                                        "decision": "Require human agent review/edit before committing AI wrap-up summary to CRM.",
                                    }
                                ],
                                "change_summary": "Initial complete PRD v1 from contextual discovery",
                            }
                        ),
                    },
                ],
                "prompt_tokens": 620,
                "completion_tokens": 310,
                "estimated_cost_usd": 0.0046,
                "latency_ms": 180,
            }

        return {
            "model": "mock-gpt-4o",
            "content": (
                "I have classified this as `new_feature`, generated **PRD v1: AI Post-Call Wrap-Up Summarizer & Inline Payment Timeline**, "
                "and submitted a PM sign-off request. You can inspect or edit any section in the PRD Generator."
            ),
            "tool_calls": [],
            "prompt_tokens": 750,
            "completion_tokens": 45,
            "estimated_cost_usd": 0.0023,
            "latency_ms": 95,
        }


def test_ambiguous_requirement_to_editable_prd_and_pm_signoff(tmp_path: Path) -> None:
    db_path = tmp_path / "prd_flow.db"
    sb_db = tmp_path / "prd_flow_sb.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)
    llm = _Scenario2PMMockLLM()

    # 1. Launch ambiguous Scenario 2 request
    issue = launch_scenario_issue("scenario_2_ambiguous_requirement", db_path=db_path)

    # Turn 1: Ambiguous prompt -> challenges assumptions, asks clarifying questions, NO premature PRD
    t1 = run_agent_turn(
        issue_id=issue["id"],
        user_message=issue["initial_prompt"],
        persist_user_message=False,
        db_path=db_path,
        sandbox_db_path=sb_db,
        llm_client=llm,
    )
    assert "clarify" in t1["reply"].lower()
    assert repo.get_prd_for_issue(issue["id"], db_path=db_path) is None

    # Turn 2: User supplies bottleneck & metric -> generates complete PRD v1
    t2 = run_agent_turn(
        issue_id=issue["id"],
        user_message=(
            "Agents spend 4 minutes after every call manually summarizing notes and checking payment history "
            "across 3 screens. Target: cut post-call wrap-up time by 40% without losing compliance accuracy."
        ),
        sender_user_id="usr-requester-01",
        sender_type="user",
        persist_user_message=True,
        db_path=db_path,
        sandbox_db_path=sb_db,
        llm_client=llm,
    )
    assert t2["status"] == "completed"

    prd_v1 = repo.get_prd_for_issue(issue["id"], db_path=db_path)
    assert prd_v1 is not None
    assert prd_v1["current_version"] == 1
    assert prd_v1["status"] == "pending_approval"
    v1_data = prd_v1["versions"][0]
    assert len(v1_data["acceptance_criteria"]) == 4
    assert len(v1_data["success_metrics"]) == 3
    assert set(v1_data["sections"].keys()) == {
        "problem_statement",
        "affected_users",
        "proposed_solution",
        "alternatives_considered",
        "edge_cases",
        "dependencies",
        "unanswered_questions",
    }

    # 2. Edit PRD in the live Streamlit PRD Generator UI & approve as PM
    old_env = os.environ.get("NEXUS_DB_PATH")
    os.environ["NEXUS_DB_PATH"] = str(db_path)
    try:
        at = AppTest.from_file("app.py", default_timeout=20)
        at.run()
        # Switch persona to PM (Arjun Kapoor) and open PRD Generator
        pm_option = [opt for opt in at.sidebar.selectbox[0].options if "(PM)" in opt][0]
        at.sidebar.selectbox[0].set_value(pm_option).run()
        at.sidebar.radio[0].set_value("PRD Generator").run()
        assert not at.exception

        # Edit Acceptance Criteria & Version Change Summary in the form and submit
        ac_area = [ta for ta in at.text_area if "Acceptance Criteria" in ta.label][0]
        ac_area.set_value(
            ac_area.value + "\nAudit log records every edited wrap-up summary submission."
        )
        summary_in = [ti for ti in at.text_input if ti.label == "Version Change Summary"][0]
        summary_in.set_value("PM added audit log acceptance criterion (v2)")
        save_btn = [b for b in at.button if b.label == "Save as New Immutable PRD Version"][0]
        save_btn.click().run()
        assert not at.exception

        # Verify v2 saved without overwriting v1
        prd_v2 = repo.get_prd_for_issue(issue["id"], db_path=db_path)
        assert prd_v2["current_version"] == 2
        assert len(prd_v2["versions"]) == 2
        assert len(prd_v2["versions"][0]["acceptance_criteria"]) == 5
        assert prd_v2["versions"][0]["authored_by"] == "human:pm"

        # Approve PRD as PM -> generates engineering task
        approve_btn = [b for b in at.button if b.label == "Approve PRD & Generate Engineering Task"][0]
        approve_btn.click().run()
        assert not at.exception

        prd_final = repo.get_prd_for_issue(issue["id"], db_path=db_path)
        assert prd_final["status"] == "approved"
        tasks = repo.list_engineering_tasks(issue["id"], db_path=db_path)
        assert len(tasks) == 1
        assert tasks[0]["task_key"].startswith("ENG-")
    finally:
        if old_env is None:
            os.environ.pop("NEXUS_DB_PATH", None)
        else:
            os.environ["NEXUS_DB_PATH"] = old_env
