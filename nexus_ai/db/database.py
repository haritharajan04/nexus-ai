"""SQLite database initialization and connection management for Nexus AI."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from nexus_ai.config import get_settings


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    """Generate a UUID4 string."""
    return str(uuid.uuid4())


def to_json(value: Any) -> str:
    """Serialize Python object to compact JSON string."""
    return json.dumps(value, ensure_ascii=False, default=str)


def from_json(value: str | None, default: Any = None) -> Any:
    """Safely deserialize JSON string."""
    if not value:
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('requester', 'pm', 'engineer', 'admin')),
    department TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS issues (
    id TEXT PRIMARY KEY,
    issue_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    initial_prompt TEXT NOT NULL,
    requester_id TEXT NOT NULL REFERENCES users(id),
    assigned_owner_id TEXT REFERENCES users(id),
    status TEXT NOT NULL CHECK (status IN (
        'gathering_context',
        'investigating',
        'awaiting_approval',
        'in_progress',
        'resolved_autonomously',
        'escalated',
        'pending_validation',
        'closed',
        'reopened'
    )) DEFAULT 'gathering_context',
    current_classification TEXT NOT NULL CHECK (current_classification IN (
        'bug', 'new_feature', 'enhancement', 'config_or_ops', 'duplicate', 'unclassified'
    )) DEFAULT 'unclassified',
    classification_confidence REAL DEFAULT 0.0,
    priority TEXT NOT NULL CHECK (priority IN ('low', 'medium', 'high', 'critical')) DEFAULT 'medium',
    duplicate_of_issue_id TEXT REFERENCES issues(id),
    reopen_count INTEGER NOT NULL DEFAULT 0,
    last_activity_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL CHECK (sender_type IN ('user', 'stakeholder', 'assistant', 'system')),
    sender_user_id TEXT REFERENCES users(id),
    sender_label TEXT,
    content TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_issue ON messages(issue_id, created_at);

CREATE TABLE IF NOT EXISTS classification_history (
    id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    previous_classification TEXT,
    new_classification TEXT NOT NULL CHECK (new_classification IN (
        'bug', 'new_feature', 'enhancement', 'config_or_ops', 'duplicate'
    )),
    confidence REAL NOT NULL,
    rationale TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '[]',
    changed_by TEXT NOT NULL CHECK (changed_by IN ('ai_agent', 'human_override')),
    actor_user_id TEXT REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS investigations (
    id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    expected_behavior TEXT,
    actual_behavior TEXT,
    reproduction_steps_json TEXT NOT NULL DEFAULT '[]',
    log_findings_json TEXT NOT NULL DEFAULT '[]',
    db_findings_json TEXT NOT NULL DEFAULT '[]',
    code_findings_json TEXT NOT NULL DEFAULT '[]',
    root_cause_hypothesis TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'running', 'root_cause_found', 'fix_validated', 'failed_escalated', 'inconclusive'
    )) DEFAULT 'running',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS patch_attempts (
    id TEXT PRIMARY KEY,
    investigation_id TEXT NOT NULL REFERENCES investigations(id) ON DELETE CASCADE,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL,
    branch_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    diff_content TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    test_command TEXT NOT NULL,
    test_passed INTEGER,
    test_output TEXT,
    pr_number TEXT,
    pr_title TEXT,
    pr_status TEXT NOT NULL CHECK (pr_status IN ('none', 'pending_review', 'approved', 'rejected', 'reverted')) DEFAULT 'none',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prds (
    id TEXT PRIMARY KEY,
    issue_id TEXT UNIQUE NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    current_version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (status IN (
        'draft', 'conflict_blocked', 'pending_approval', 'approved', 'superseded'
    )) DEFAULT 'draft',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prd_versions (
    id TEXT PRIMARY KEY,
    prd_id TEXT NOT NULL REFERENCES prds(id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL,
    sections_json TEXT NOT NULL,
    acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
    success_metrics_json TEXT NOT NULL DEFAULT '[]',
    agreed_decisions_json TEXT NOT NULL DEFAULT '[]',
    change_summary TEXT NOT NULL,
    authored_by TEXT NOT NULL DEFAULT 'ai_agent',
    created_at TEXT NOT NULL,
    UNIQUE (prd_id, version_number)
);

CREATE TABLE IF NOT EXISTS prd_conflicts (
    id TEXT PRIMARY KEY,
    prd_id TEXT NOT NULL REFERENCES prds(id) ON DELETE CASCADE,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    section_key TEXT NOT NULL,
    existing_decision TEXT NOT NULL,
    existing_stakeholder TEXT,
    conflicting_requirement TEXT NOT NULL,
    conflicting_stakeholder TEXT,
    ai_analysis TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'resolved')) DEFAULT 'open',
    resolution_choice TEXT,
    resolved_by TEXT REFERENCES users(id),
    resolved_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS engineering_tasks (
    id TEXT PRIMARY KEY,
    task_key TEXT UNIQUE NOT NULL,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    prd_id TEXT REFERENCES prds(id),
    investigation_id TEXT REFERENCES investigations(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    task_type TEXT NOT NULL CHECK (task_type IN ('bug_escalation', 'feature_task', 'config_change')),
    priority TEXT NOT NULL CHECK (priority IN ('low', 'medium', 'high', 'critical')) DEFAULT 'medium',
    status TEXT NOT NULL CHECK (status IN (
        'todo', 'in_progress', 'blocked', 'in_review', 'done', 'reopened'
    )) DEFAULT 'todo',
    blockers_json TEXT NOT NULL DEFAULT '[]',
    assignee_id TEXT REFERENCES users(id),
    due_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ticket_followups (
    id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    task_id TEXT REFERENCES engineering_tasks(id) ON DELETE CASCADE,
    followup_type TEXT NOT NULL CHECK (followup_type IN (
        'pending_info', 'pending_approval', 'blocker_nudge', 'requester_update', 'post_delivery_check'
    )),
    target_user_id TEXT REFERENCES users(id),
    message TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('scheduled', 'sent', 'acknowledged', 'resolved')) DEFAULT 'sent',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    approval_type TEXT NOT NULL CHECK (approval_type IN (
        'merge_pr', 'signoff_prd', 'resolve_conflict', 'config_change', 'escalation_ack'
    )),
    target_id TEXT NOT NULL,
    required_role TEXT NOT NULL CHECK (required_role IN ('pm', 'engineer', 'admin')),
    summary TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected')) DEFAULT 'pending',
    decided_by TEXT REFERENCES users(id),
    decision_notes TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_items (
    id TEXT PRIMARY KEY,
    item_type TEXT NOT NULL CHECK (item_type IN (
        'resolved_bug', 'product_doc', 'historical_prd', 'business_rule', 'ai_correction'
    )),
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    source_issue_id TEXT REFERENCES issues(id),
    is_active INTEGER NOT NULL DEFAULT 1,
    superseded_by TEXT REFERENCES knowledge_items(id),
    embedding_json TEXT,
    created_by TEXT REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    trigger_message_id TEXT REFERENCES messages(id),
    model_used TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'circuit_broken')),
    iterations INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
    latency_ms INTEGER DEFAULT 0,
    error_message TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id TEXT PRIMARY KEY,
    agent_run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    step_index INTEGER NOT NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    result_summary_json TEXT,
    status TEXT NOT NULL CHECK (status IN ('success', 'error', 'blocked_by_guardrail')),
    duration_ms INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id TEXT PRIMARY KEY,
    issue_id TEXT REFERENCES issues(id) ON DELETE SET NULL,
    actor_type TEXT NOT NULL CHECK (actor_type IN ('user', 'ai_agent', 'system')),
    actor_id TEXT,
    action TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id TEXT PRIMARY KEY,
    run_label TEXT NOT NULL,
    model_name TEXT NOT NULL,
    total_cases INTEGER NOT NULL,
    passed_cases INTEGER NOT NULL,
    avg_judge_score REAL DEFAULT 0.0,
    total_cost_usd REAL DEFAULT 0.0,
    avg_latency_ms INTEGER DEFAULT 0,
    results_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def init_db(db_path: Path | None = None) -> Path:
    """Initialize SQLite schema if tables do not exist."""
    path = db_path or get_settings().nexus_db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()
    return path


@contextmanager
def get_conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a configured SQLite connection with row_factory and foreign keys."""
    path = db_path or get_settings().nexus_db_path
    if not path.exists():
        init_db(path)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
