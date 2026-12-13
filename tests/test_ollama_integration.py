"""Tests for local Ollama (qwen2.5:3b) configuration, error handling, and live tool calling."""

from __future__ import annotations

from pathlib import Path
import pytest

from nexus_ai.agent.orchestrator import run_agent_turn
from nexus_ai.config import estimate_cost_usd, get_settings
from nexus_ai.db import repositories as repo
from nexus_ai.db.seed import seed_all
from nexus_ai.llm.openai_client import LLMConnectionError, OpenAIClientWrapper, check_ollama_health
from sandbox_app.seed_sandbox import SANDBOX_LOGS_PATH, seed_sandbox_db


def test_ollama_provider_config_and_zero_cost() -> None:
    s = get_settings()
    assert s.effective_provider() == "ollama"
    assert s.ollama_base_url == "http://localhost:11434"
    assert s.active_model("ollama") == s.ollama_model
    assert s.is_llm_configured(provider_override="ollama") is True
    assert s.effective_provider("openai") == "openai"
    assert estimate_cost_usd("qwen2.5:3b", 1000, 500, provider="ollama") == 0.0


def test_ollama_connection_error_handled_gracefully(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "ollama_err.db"
    sb_db = tmp_path / "ollama_err_sb.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:19999")
    monkeypatch.setenv("OLLAMA_TIMEOUT_SECONDS", "2.0")

    ok, _, msg = check_ollama_health("http://127.0.0.1:19999", timeout=1.0)
    assert ok is False
    assert "unreachable" in msg.lower()

    issue = repo.create_issue("Unreachable Ollama test", "Test error handling", "usr-requester-01", db_path=db_path)
    with pytest.raises(LLMConnectionError, match="Could not connect to Ollama"):
        run_agent_turn(
            issue_id=issue["id"],
            user_message="Check logs",
            persist_user_message=False,
            provider_override="ollama",
            db_path=db_path,
            sandbox_db_path=sb_db,
        )

    runs = repo.list_agent_runs_with_tools(issue["id"], db_path=db_path)
    assert len(runs) == 1
    assert runs[0]["status"] == "failed"
    assert "Could not connect to Ollama" in (runs[0]["error_message"] or "")


@pytest.mark.skipif(
    not check_ollama_health()[0],
    reason="Local Ollama server not reachable at http://localhost:11434",
)
def test_live_ollama_qwen_tool_calling_and_classification(tmp_path: Path) -> None:
    """Verify real local Ollama qwen2.5:3b executes backend tools and classifies/responds cleanly."""
    db_path = tmp_path / "ollama_live.db"
    sb_db = tmp_path / "ollama_live_sb.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)

    issue = repo.create_issue(
        "After 7 PM dialer block",
        "The system is not allowing agents to call customers after 7 PM. Please check dialer logs and config and classify this issue.",
        "usr-requester-01",
        db_path=db_path,
    )
    turn = run_agent_turn(
        issue_id=issue["id"],
        user_message=issue["initial_prompt"],
        persist_user_message=False,
        provider_override="ollama",
        db_path=db_path,
        sandbox_db_path=sb_db,
        sandbox_logs_path=SANDBOX_LOGS_PATH,
    )
    assert turn["status"] == "completed"
    assert turn["estimated_cost_usd"] == 0.0
    assert len(turn["reply"]) > 0
    assert len(turn["tools_executed"]) >= 1
    runs = repo.list_agent_runs_with_tools(issue["id"], db_path=db_path)
    assert runs[0]["model_used"] == get_settings().ollama_model
    assert runs[0]["status"] == "completed"


@pytest.mark.skipif(
    not check_ollama_health()[0],
    reason="Local Ollama server not reachable at http://localhost:11434",
)
def test_live_ollama_ai_productivity_feature_classification_and_questions(tmp_path: Path) -> None:
    """Verify AI productivity feature request classifies as new_feature/enhancement and asks follow-ups."""
    db_path = tmp_path / "ollama_prod.db"
    sb_db = tmp_path / "ollama_prod_sb.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)

    prompt = (
        "We want to introduce AI to improve the productivity of our customer support agents. "
        "Currently, agents spend considerable time responding to repetitive queries, summarising customer conversations "
        "and handling support tickets. We want to explore how AI can automate or simplify these activities. "
        "We haven't finalised the exact features yet and need help identifying the best solution."
    )
    issue = repo.create_issue("AI support agent productivity", prompt, "usr-requester-01", db_path=db_path)
    turn = run_agent_turn(
        issue_id=issue["id"],
        user_message=prompt,
        persist_user_message=False,
        provider_override="ollama",
        db_path=db_path,
        sandbox_db_path=sb_db,
        sandbox_logs_path=SANDBOX_LOGS_PATH,
    )
    assert turn["status"] == "completed"
    updated = repo.get_issue(issue["id"], db_path=db_path)
    assert updated["current_classification"] in ("new_feature", "enhancement"), (
        f"Expected new_feature or enhancement, got {updated['current_classification']}"
    )
    assert "?" in turn["reply"]
    runs = repo.list_agent_runs_with_tools(issue["id"], db_path=db_path)
    assert len(runs[0]["tool_calls"]) >= 1
    for tc in runs[0]["tool_calls"]:
        assert tc["status"] == "success", f"Unexpected failed tool call: {tc}"
        assert "/sandbox_app/services/ai_support" not in str(tc.get("arguments", ""))
        if tc["tool_name"] == "search_knowledge":
            assert "<UNTRUSTED_DATA>" not in str(tc.get("arguments", ""))
        assert tc.get("result_summary", {}).get("new_classification") != "unclassified"


@pytest.mark.skipif(
    not check_ollama_health()[0],
    reason="Local Ollama server not reachable at http://localhost:11434",
)
def test_live_ollama_scenario_1_continues_beyond_classification_and_config(tmp_path: Path) -> None:
    """Verify Scenario 1 clarification turn continues into real sandbox evidence tools rather than stopping at config."""
    db_path = tmp_path / "ollama_s1.db"
    sb_db = tmp_path / "ollama_s1_sb.db"
    seed_all(db_path)
    seed_sandbox_db(sb_db)

    issue = repo.create_issue(
        "Collection dashboard showing incorrect numbers",
        "The collection dashboard is showing incorrect numbers.",
        "usr-requester-01",
        db_path=db_path,
    )
    repo.add_message(
        issue["id"],
        "assistant",
        "1. Does this affect all user roles? 2. Were there recent pipeline changes?",
        sender_label="Nexus AI Agent",
        db_path=db_path,
    )
    followup = (
        "The incorrect numbers appear for all user roles. There was a recent change to the collection data "
        "processing pipeline. I haven't checked whether the issue persists in the sandbox environment. "
        "Please investigate the pipeline and dashboard code to identify the root cause."
    )
    turn = run_agent_turn(
        issue_id=issue["id"],
        user_message=followup,
        sender_user_id="usr-admin-01",
        sender_type="stakeholder",
        sender_label="Kavya Nair (ADMIN)",
        persist_user_message=True,
        provider_override="ollama",
        db_path=db_path,
        sandbox_db_path=sb_db,
        sandbox_logs_path=SANDBOX_LOGS_PATH,
    )
    assert turn["status"] in ("completed", "circuit_broken")
    executed = {t["tool"] for t in turn["tools_executed"] if t["status"] == "success"}
    assert executed & {"query_sandbox_db", "read_sandbox_logs", "search_sandbox_code", "read_sandbox_code", "inspect_sandbox_api"}, (
        f"Expected sandbox investigation beyond triage/config, executed={executed}"
    )
    updated = repo.get_issue(issue["id"], db_path=db_path)
    assert updated["current_classification"] == "bug", f"Expected bug classification from evidence, got {updated['current_classification']}"
    assert len(turn["reply"]) > 20


def test_cloud_secrets_fallback_and_fresh_sqlite_seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Streamlit secrets fallback configures hosted API without inheriting local .env."""
    import streamlit as st
    import nexus_ai.config as cfg

    # Simulate a fresh Streamlit Community Cloud container where no local .env exists
    monkeypatch.setattr(cfg, "load_dotenv", lambda *args, **kwargs: False)
    for var in ("LLM_PROVIDER", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OLLAMA_BASE_URL", "OLLAMA_MODEL"):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setattr(
        st,
        "secrets",
        {
            "LLM_PROVIDER": "openai",
            "OPENAI_API_KEY": "sk-test-cloud-secret-1234567890",
            "OPENAI_BASE_URL": "https://api.example.com/v1",
        },
        raising=False,
    )

    s = cfg.get_settings()
    assert cfg.has_explicit_llm_provider() is True
    assert s.effective_provider() == "openai"
    assert s.has_valid_api_key() is True
    assert s.openai_base_url == "https://api.example.com/v1"

    fresh_db = tmp_path / "fresh_cloud" / "nexus_ai.db"
    fresh_sb_db = tmp_path / "fresh_cloud" / "sandbox_ops.db"
    assert not fresh_db.exists()
    seed_all(fresh_db)
    seed_sandbox_db(fresh_sb_db)
    assert fresh_db.exists()
    assert fresh_sb_db.exists()
    assert len(repo.list_users(db_path=fresh_db)) == 4
