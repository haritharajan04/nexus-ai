"""Tests for five-way classification using unseen natural-language requests."""

from __future__ import annotations

import json
from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest

from nexus_ai.agent.orchestrator import _build_context_snapshot, run_agent_turn
from nexus_ai.agent.tools import ToolContext, execute_tool
from nexus_ai.config import get_settings
from nexus_ai.db import repositories as repo
from nexus_ai.db.seed import seed_all
from nexus_ai.knowledge.retriever import search_knowledge_items
from sandbox_app.seed_sandbox import SANDBOX_LOGS_PATH, seed_sandbox_db

UNSEEN_FIVE_WAY_REQUESTS = [
    {
        "expected": "bug",
        "title": "Penalty fee ignores partial borrower payment",
        "prompt": (
            "When borrowers clear part of their overdue loan balance, the penalty fee still calculates "
            "on the original full amount instead of what remains unpaid."
        ),
        "kb_expect_tag": "late_fee",
    },
    {
        "expected": "new_feature",
        "title": "Automated 8 PM supervisor escalation digest",
        "prompt": (
            "We want a brand-new automated end-of-shift supervisor digest emailed at 8 PM showing "
            "unresolved escalations and SLA breaches across all zones."
        ),
        "kb_expect_tag": None,
    },
    {
        "expected": "enhancement",
        "title": "Add overdue principal sort chip to Dialer v2",
        "prompt": (
            "Can we add a quick filter chip on the Dialer v2 queue screen so agents can sort "
            "callbacks by highest overdue principal?"
        ),
        "kb_expect_tag": "dialer",
    },
    {
        "expected": "config_or_ops",
        "title": "Evening shift calls rejected at 7:22 PM",
        "prompt": (
            "Outbound calls from our evening shift team are getting rejected at 7:22 PM — "
            "please check if an operational calling-window policy is active."
        ),
        "kb_expect_tag": "7pm",
    },
    {
        "expected": "duplicate",
        "title": "5% late charge on full principal after partial payment",
        "prompt": (
            "Borrowers who already made a partial payment are still being overcharged a 5% late "
            "charge calculated against their total original loan principal."
        ),
        "kb_expect_tag": "late_fee",
    },
]


class _UnseenRoutingMockLLM:
    """Routes each unseen request through real search_knowledge + classify_issue tools."""

    def __init__(self, expected_category: str, duplicate_key: str | None = None) -> None:
        self.expected_category = expected_category
        self.duplicate_key = duplicate_key
        self.step = 0

    def chat_completion(self, messages, tools=None, model=None, temperature=0.2):
        self.step += 1
        if self.step == 1:
            args = {
                "category": self.expected_category,
                "confidence": 0.93,
                "rationale": f"Classified unseen request as {self.expected_category} after inspecting context.",
                "evidence": ["Unseen natural-language intake", "Knowledge base context"],
            }
            if self.duplicate_key:
                args["duplicate_of_issue_key"] = self.duplicate_key
            return {
                "model": "mock-gpt-4o",
                "content": "",
                "tool_calls": [
                    {
                        "id": f"call_cls_{self.expected_category}",
                        "name": "classify_issue",
                        "arguments_raw": json.dumps(args),
                    }
                ],
                "prompt_tokens": 280,
                "completion_tokens": 45,
                "estimated_cost_usd": 0.0011,
                "latency_ms": 85,
            }
        return {
            "model": "mock-gpt-4o",
            "content": f"Classified this request as `{self.expected_category}`.",
            "tool_calls": [],
            "prompt_tokens": 330,
            "completion_tokens": 20,
            "estimated_cost_usd": 0.0010,
            "latency_ms": 70,
        }


def test_five_way_classification_schema_persistence_and_kb_on_unseen_requests(tmp_path: Path) -> None:
    """Verify all 5 categories persist cleanly, link duplicates, reject invalid categories, and filter in UI."""
    db_path = tmp_path / "five_way.db"
    sb_db = tmp_path / "five_way_sb.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)

    first_bug_key: str | None = None
    created_ids: dict[str, str] = {}

    for case in UNSEEN_FIVE_WAY_REQUESTS:
        # 1. Verify KB retrieval handles unseen wording
        if case["kb_expect_tag"]:
            hits = search_knowledge_items(case["prompt"], top_k=5, include_inactive=False, db_path=db_path)
            all_tags = {t for h in hits for t in h.get("tags", [])}
            assert case["kb_expect_tag"] in all_tags, (
                f"Expected KB tag '{case['kb_expect_tag']}' for unseen prompt '{case['title']}', got {all_tags}"
            )

        # 2. Create issue and run orchestrator classification
        issue = repo.create_issue(case["title"], case["prompt"], "usr-requester-01", db_path=db_path)
        if case["expected"] == "bug":
            first_bug_key = issue["issue_key"]

        dup_key = first_bug_key if case["expected"] == "duplicate" else None
        if case["expected"] == "duplicate":
            snapshot = _build_context_snapshot(issue["id"], case["prompt"], db_path=db_path)
            assert "SIMILAR EXISTING ISSUES" in snapshot
            assert first_bug_key in snapshot
        turn = run_agent_turn(
            issue_id=issue["id"],
            user_message=case["prompt"],
            persist_user_message=False,
            db_path=db_path,
            sandbox_db_path=sb_db,
            sandbox_logs_path=SANDBOX_LOGS_PATH,
            llm_client=_UnseenRoutingMockLLM(case["expected"], duplicate_key=dup_key),
        )
        assert turn["status"] == "completed"

        saved = repo.get_issue(issue["id"], db_path=db_path)
        assert saved["current_classification"] == case["expected"]
        assert float(saved["classification_confidence"]) >= 0.9
        if case["expected"] == "duplicate":
            assert saved["duplicate_of_issue_id"] == created_ids["bug"]

        hist = repo.list_classification_history(issue["id"], db_path=db_path)
        assert len(hist) == 1 and hist[0]["new_classification"] == case["expected"]
        created_ids[case["expected"]] = issue["id"]

    # 3. Verify invalid category is rejected by Pydantic schema validation
    ctx = ToolContext(created_ids["bug"], db_path=db_path)
    bad_status, bad_res = execute_tool(
        "classify_issue",
        {"category": "invalid_category", "confidence": 0.9, "rationale": "Bad", "evidence": []},
        ctx,
    )
    assert bad_status == "error"
    assert "Invalid arguments" in bad_res["error"]

    # 4. Verify Streamlit Overview classification filter works across all 5 categories
    # (Point NEXUS_DB_PATH to our populated temp DB)
    import os
    old_env = os.environ.get("NEXUS_DB_PATH")
    os.environ["NEXUS_DB_PATH"] = str(db_path)
    try:
        at = AppTest.from_file("app.py", default_timeout=20)
        at.run()
        assert not at.exception
        for cat in ["bug", "new_feature", "enhancement", "config_or_ops", "duplicate"]:
            at.selectbox(key="overview_class_filter").set_value(cat).run()
            assert not at.exception
            df = at.dataframe[0].value
            assert len(df) == 1
            assert df.iloc[0]["Classification"] == cat
    finally:
        if old_env is None:
            os.environ.pop("NEXUS_DB_PATH", None)
        else:
            os.environ["NEXUS_DB_PATH"] = old_env


@pytest.mark.skipif(
    get_settings().effective_provider() != "openai" or not get_settings().has_valid_api_key(),
    reason="LLM_PROVIDER is not 'openai' or OPENAI_API_KEY not configured; skipping live OpenAI 5-way test.",
)
def test_live_openai_five_way_unseen_classification(tmp_path: Path) -> None:
    """Live OpenAI end-to-end test classifying 5 unseen natural-language requests."""
    db_path = tmp_path / "live_five_way.db"
    sb_db = tmp_path / "live_five_way_sb.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)

    for case in UNSEEN_FIVE_WAY_REQUESTS:
        issue = repo.create_issue(case["title"], case["prompt"], "usr-requester-01", db_path=db_path)
        run_agent_turn(
            issue_id=issue["id"],
            user_message=case["prompt"],
            persist_user_message=False,
            db_path=db_path,
            sandbox_db_path=sb_db,
            sandbox_logs_path=SANDBOX_LOGS_PATH,
        )
        updated = repo.get_issue(issue["id"], db_path=db_path)
        assert updated["current_classification"] == case["expected"], (
            f"Prompt '{case['title']}' classified as {updated['current_classification']} instead of {case['expected']}"
        )
