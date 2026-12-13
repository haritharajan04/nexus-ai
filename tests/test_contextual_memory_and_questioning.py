"""Tests for contextual questioning and persistent conversation memory across multiple messages."""

from __future__ import annotations

import json
from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest

from nexus_ai.agent.orchestrator import run_agent_turn
from nexus_ai.db import repositories as repo
from nexus_ai.db.seed import seed_all
from sandbox_app.seed_sandbox import seed_sandbox_db


@pytest.fixture
def multi_turn_env(tmp_path: Path):
    db_path = tmp_path / "memory_test.db"
    sb_db = tmp_path / "sandbox_memory.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)
    return db_path, sb_db


class _RecordingMultiTurnLLM:
    """Records every message payload passed by run_agent_turn across consecutive turns."""

    def __init__(self) -> None:
        self.recorded_payloads: list[list[dict]] = []

    def chat_completion(self, messages, tools=None, model=None, temperature=0.2):
        self.recorded_payloads.append([dict(m) for m in messages])
        turn_idx = len(self.recorded_payloads)

        # Turn 1: Ambiguous initial bug -> asks targeted clarifying questions (no premature patch)
        if turn_idx == 1:
            return {
                "model": "mock-gpt-4o",
                "content": (
                    "To investigate the collection dashboard discrepancy, could you clarify: "
                    "(1) Which zone/date range is affected, and (2) which metric differs from settlement reports?"
                ),
                "tool_calls": [],
                "prompt_tokens": 300,
                "completion_tokens": 40,
                "estimated_cost_usd": 0.0011,
                "latency_ms": 90,
            }

        # Turn 2: User answered West Zone + 20% higher -> agent classifies + queries real sandbox DB
        if turn_idx == 2:
            return {
                "model": "mock-gpt-4o",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_cls_1",
                        "name": "classify_issue",
                        "arguments_raw": json.dumps(
                            {
                                "category": "bug",
                                "confidence": 0.94,
                                "rationale": "West Zone recovered total is ~20% higher than settlement reports.",
                                "evidence": ["User confirmed West Zone and 20% discrepancy"],
                            }
                        ),
                    },
                    {
                        "id": "call_sql_1",
                        "name": "query_sandbox_db",
                        "arguments_raw": json.dumps(
                            {
                                "sql_query": "SELECT status, SUM(amount) AS total FROM collections_payments WHERE zone = 'West' GROUP BY status"
                            }
                        ),
                    },
                ],
                "prompt_tokens": 420,
                "completion_tokens": 65,
                "estimated_cost_usd": 0.0017,
                "latency_ms": 110,
            }

        if turn_idx == 3:
            return {
                "model": "mock-gpt-4o",
                "content": (
                    "I verified West Zone in sandbox_ops.db: PAID totals 100,000.00 while REFUNDED adds 20,000.00, "
                    "matching your 20% discrepancy."
                ),
                "tool_calls": [],
                "prompt_tokens": 500,
                "completion_tokens": 35,
                "estimated_cost_usd": 0.0016,
                "latency_ms": 85,
            }

        # Turn 4 (Stakeholder follow-up): Sees prior 2 turns + classification + DB investigation
        return {
            "model": "mock-gpt-4o",
            "content": "Understood — I have logged Finance's reconciliation requirement alongside the West Zone investigation.",
            "tool_calls": [],
            "prompt_tokens": 580,
            "completion_tokens": 25,
            "estimated_cost_usd": 0.0017,
            "latency_ms": 80,
        }


def test_contextual_questioning_and_persistent_memory_across_turns(multi_turn_env) -> None:
    db_path, sb_db = multi_turn_env
    llm = _RecordingMultiTurnLLM()

    # Initial ambiguous issue created by Ops Lead
    issue = repo.create_issue(
        title="Dashboard mismatch",
        initial_prompt="The collection dashboard is showing incorrect numbers.",
        requester_id="usr-requester-01",
        db_path=db_path,
    )

    # Turn 1: Run agent on vague initial message (persist_user_message=False since create_issue saved it)
    t1 = run_agent_turn(
        issue_id=issue["id"],
        user_message="The collection dashboard is showing incorrect numbers.",
        persist_user_message=False,
        db_path=db_path,
        sandbox_db_path=sb_db,
        llm_client=llm,
    )
    assert "zone" in t1["reply"].lower()
    assert len(t1["tools_executed"]) == 0  # Clarified before patching

    # Turn 2: Requester answers clarifying questions
    t2 = run_agent_turn(
        issue_id=issue["id"],
        user_message="Today's total recovered amount looks ~20% higher than settlement reports for West Zone.",
        sender_user_id="usr-requester-01",
        sender_type="user",
        persist_user_message=True,
        db_path=db_path,
        sandbox_db_path=sb_db,
        llm_client=llm,
    )
    assert "100,000.00" in t2["reply"]
    assert "20,000.00" in t2["reply"]

    # Turn 3: Secondary stakeholder (Admin/Compliance) chimes in on the SAME issue thread
    t3 = run_agent_turn(
        issue_id=issue["id"],
        user_message="Kavya (Risk): Please also ensure REFUNDED rows remain excluded in daily_rollups.",
        sender_user_id="usr-admin-01",
        sender_type="stakeholder",
        sender_label="Kavya Nair (admin)",
        persist_user_message=True,
        db_path=db_path,
        sandbox_db_path=sb_db,
        llm_client=llm,
    )
    assert t3["status"] == "completed"

    # Verify persistent memory in SQLite across all turns (3 user/stakeholder + 3 assistant = 6 messages)
    persisted_msgs = repo.list_messages(issue["id"], db_path=db_path)
    assert len(persisted_msgs) == 6
    assert [m["sender_type"] for m in persisted_msgs] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "stakeholder",
        "assistant",
    ]

    # Verify Turn 3 (4th LLM call) received ALL prior messages + classification + investigation state
    last_payload = llm.recorded_payloads[-1]
    joined_payload = "\n".join(str(m.get("content", "")) for m in last_payload)
    assert "The collection dashboard is showing incorrect numbers." in joined_payload
    assert "Which zone/date range is affected".lower() in joined_payload.lower()
    assert "20% higher than settlement reports for West Zone" in joined_payload
    assert "Kavya (Risk)" in joined_payload
    assert "Current Classification: bug" in joined_payload


def test_long_conversation_retains_initial_request_beyond_20_messages(multi_turn_env) -> None:
    db_path, sb_db = multi_turn_env
    llm = _RecordingMultiTurnLLM()

    issue = repo.create_issue(
        title="Long memory check",
        initial_prompt="ORIGINAL_ANCHOR_BUG: West Zone totals are inflated.",
        requester_id="usr-requester-01",
        db_path=db_path,
    )
    for idx in range(1, 25):
        repo.add_message(issue["id"], "user", f"Follow-up turn #{idx}", sender_user_id="usr-requester-01", db_path=db_path)

    run_agent_turn(
        issue_id=issue["id"],
        user_message="Turn #25 final check",
        sender_user_id="usr-requester-01",
        persist_user_message=True,
        db_path=db_path,
        sandbox_db_path=sb_db,
        llm_client=llm,
    )

    payload_text = "\n".join(str(m.get("content", "")) for m in llm.recorded_payloads[0])
    assert "ORIGINAL_ANCHOR_BUG: West Zone totals are inflated." in payload_text
    assert "Turn #25 final check" in payload_text


def test_streamlit_multi_message_persistence_across_navigation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_DB_PATH", str(tmp_path / "ui_memory.db"))
    at = AppTest.from_file("app.py", default_timeout=20)
    at.run()
    # Launch Scenario 1 from Overview
    at.button(key="launch_scenario_1_ambiguous_bug").click().run()
    assert not at.exception

    # Post two consecutive messages in AI Assistant using 'Post Message Only'
    reply_ta = [ta for ta in at.text_area if ta.label == "Reply or add stakeholder input"][0]
    reply_ta.set_value("Clarification 1: West Zone recovery metric is off by 20%.").run()
    post_btn = [b for b in at.button if b.label == "Post Message Only"][0]
    post_btn.click().run()
    assert not at.exception

    reply_ta = [ta for ta in at.text_area if ta.label == "Reply or add stakeholder input"][0]
    reply_ta.set_value("Clarification 2: Issue started after today's 12:10 UTC refund.").run()
    post_btn = [b for b in at.button if b.label == "Post Message Only"][0]
    post_btn.click().run()
    assert not at.exception

    # Navigate away to Overview and back to AI Assistant -> messages must persist from SQLite
    at.sidebar.radio[0].set_value("Overview").run()
    at.sidebar.radio[0].set_value("AI Assistant").run()
    assert not at.exception

    rendered_markdown = "\n".join(m.value for m in at.markdown)
    assert "Clarification 1: West Zone recovery metric is off by 20%." in rendered_markdown
    assert "Clarification 2: Issue started after today's 12:10 UTC refund." in rendered_markdown
