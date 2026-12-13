# Nexus AI — Database Schema (PostgreSQL / Supabase)

All control-plane persistence lives in PostgreSQL (compatible with local Docker PostgreSQL 16 + `pgvector` or hosted Supabase). Operational sandbox tables for **FinPulse Ops** are kept logically isolated in a dedicated schema (`sandbox_ops`) or separate SQLite/Postgres database so the AI agent's read-only investigation queries can never read or mutate Nexus AI control-plane tables.

---

## 1. Entity Relationship Diagram

```mermaid
erDiagram
    users ||--o{ issues : "reports / owns"
    issues ||--o{ messages : "has thread"
    issues ||--o{ classification_history : "tracks"
    issues ||--o{ investigations : "undergoes"
    investigations ||--o{ patch_attempts : "tests fixes"
    issues ||--o{ prds : "produces"
    prds ||--o{ prd_versions : "versions"
    prds ||--o{ prd_conflicts : "flags"
    issues ||--o{ engineering_tickets : "creates"
    engineering_tickets ||--o{ ticket_followups : "tracks"
    issues ||--o{ approvals : "requires HITL"
    issues ||--o{ agent_runs : "executes"
    agent_runs ||--o{ tool_calls : "invokes"
    issues ||--o{ audit_logs : "audits"
```

---

## 2. Core SQL Schema DDL

```sql
-- Extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE EXTENSION IF NOT EXISTS "vector";

-- ==========================================
-- 1. USERS & RBAC
-- ==========================================
CREATE TABLE users (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('requester', 'pm', 'engineer', 'admin')),
    department TEXT,
    password_hash TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==========================================
-- 2. ISSUES & MULTI-STAKEHOLDER CONVERSATIONS
-- ==========================================
CREATE TABLE issues (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    issue_key TEXT UNIQUE NOT NULL, -- e.g. 'NX-101'
    title TEXT NOT NULL,
    initial_prompt TEXT NOT NULL,
    requester_id UUID NOT NULL REFERENCES users(id),
    assigned_owner_id UUID REFERENCES users(id),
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
    current_classification TEXT CHECK (current_classification IN (
        'bug',
        'new_feature',
        'enhancement',
        'config_or_ops',
        'duplicate',
        'unclassified'
    )) DEFAULT 'unclassified',
    classification_confidence NUMERIC(4,3),
    priority TEXT CHECK (priority IN ('low', 'medium', 'high', 'critical')) DEFAULT 'medium',
    duplicate_of_issue_id UUID REFERENCES issues(id),
    reopen_count INT NOT NULL DEFAULT 0,
    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE messages (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    issue_id UUID NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL CHECK (sender_type IN ('user', 'stakeholder', 'assistant', 'system')),
    sender_user_id UUID REFERENCES users(id),
    content TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb, -- e.g. stakeholder role tag, UI action hints
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_messages_issue_created ON messages(issue_id, created_at);

-- ==========================================
-- 3. CLASSIFICATION & RECLASSIFICATION HISTORY
-- ==========================================
CREATE TABLE classification_history (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    issue_id UUID NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    previous_classification TEXT,
    new_classification TEXT NOT NULL CHECK (new_classification IN (
        'bug', 'new_feature', 'enhancement', 'config_or_ops', 'duplicate'
    )),
    confidence NUMERIC(4,3) NOT NULL,
    rationale TEXT NOT NULL,
    evidence_summary JSONB NOT NULL DEFAULT '[]'::jsonb,
    changed_by TEXT NOT NULL CHECK (changed_by IN ('ai_agent', 'human_override')),
    actor_user_id UUID REFERENCES users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==========================================
-- 4. AUTONOMOUS BUG INVESTIGATION & PATCHING
-- ==========================================
CREATE TABLE investigations (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    issue_id UUID NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    expected_behavior TEXT,
    actual_behavior TEXT,
    reproduction_steps JSONB NOT NULL DEFAULT '[]'::jsonb,
    log_findings JSONB NOT NULL DEFAULT '[]'::jsonb,
    db_findings JSONB NOT NULL DEFAULT '[]'::jsonb,
    code_findings JSONB NOT NULL DEFAULT '[]'::jsonb,
    root_cause_hypothesis TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'running', 'root_cause_found', 'fix_validated', 'failed_escalated', 'inconclusive'
    )) DEFAULT 'running',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE patch_attempts (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    investigation_id UUID NOT NULL REFERENCES investigations(id) ON DELETE CASCADE,
    attempt_number INT NOT NULL,
    branch_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    diff_content TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    test_command TEXT NOT NULL,
    test_passed BOOLEAN,
    test_output TEXT,
    pr_number TEXT,
    pr_status TEXT CHECK (pr_status IN ('none', 'pending_review', 'approved', 'rejected', 'reverted')) DEFAULT 'none',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==========================================
-- 5. VERSIONED PRDS & CONFLICT MANAGEMENT
-- ==========================================
CREATE TABLE prds (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    issue_id UUID UNIQUE NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    current_version INT NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (status IN (
        'draft', 'conflict_blocked', 'pending_approval', 'approved', 'superseded'
    )) DEFAULT 'draft',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE prd_versions (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    prd_id UUID NOT NULL REFERENCES prds(id) ON DELETE CASCADE,
    version_number INT NOT NULL,
    sections JSONB NOT NULL, -- problem_statement, affected_users, proposed_solution, alternatives, edge_cases, dependencies, unanswered_questions
    acceptance_criteria JSONB NOT NULL DEFAULT '[]'::jsonb,
    success_metrics JSONB NOT NULL DEFAULT '[]'::jsonb,
    agreed_decisions JSONB NOT NULL DEFAULT '[]'::jsonb, -- locked clauses with stakeholder provenance
    change_summary TEXT NOT NULL,
    authored_by TEXT NOT NULL DEFAULT 'ai_agent',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (prd_id, version_number)
);

CREATE TABLE prd_conflicts (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    prd_id UUID NOT NULL REFERENCES prds(id) ON DELETE CASCADE,
    section_key TEXT NOT NULL,
    existing_decision TEXT NOT NULL,
    existing_stakeholder_id UUID REFERENCES users(id),
    conflicting_requirement TEXT NOT NULL,
    conflicting_stakeholder_id UUID REFERENCES users(id),
    ai_analysis TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'resolved')) DEFAULT 'open',
    resolution_choice TEXT,
    resolved_by UUID REFERENCES users(id),
    resolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==========================================
-- 6. ENGINEERING TICKETS, FOLLOW-UPS & APPROVALS
-- ==========================================
CREATE TABLE engineering_tickets (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    ticket_key TEXT UNIQUE NOT NULL, -- e.g. 'ENG-204'
    issue_id UUID NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    prd_id UUID REFERENCES prds(id),
    investigation_id UUID REFERENCES investigations(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    ticket_type TEXT NOT NULL CHECK (ticket_type IN ('bug_escalation', 'feature_task', 'config_change')),
    status TEXT NOT NULL CHECK (status IN (
        'todo', 'in_progress', 'blocked', 'in_review', 'done', 'reopened'
    )) DEFAULT 'todo',
    blockers JSONB NOT NULL DEFAULT '[]'::jsonb,
    assignee_id UUID REFERENCES users(id),
    due_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE ticket_followups (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    issue_id UUID NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    ticket_id UUID REFERENCES engineering_tickets(id) ON DELETE CASCADE,
    followup_type TEXT NOT NULL CHECK (followup_type IN (
        'pending_info', 'pending_approval', 'blocker_nudge', 'requester_update', 'post_delivery_check'
    )),
    target_user_id UUID REFERENCES users(id),
    message TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('scheduled', 'sent', 'acknowledged', 'resolved')) DEFAULT 'sent',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE approvals (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    issue_id UUID NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    approval_type TEXT NOT NULL CHECK (approval_type IN (
        'merge_pr', 'signoff_prd', 'resolve_conflict', 'config_change', 'escalation_ack'
    )),
    target_id UUID NOT NULL, -- references patch_attempts.id, prd_versions.id, prd_conflicts.id, etc.
    required_role TEXT NOT NULL CHECK (required_role IN ('pm', 'engineer', 'admin')),
    summary TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected')) DEFAULT 'pending',
    decided_by UUID REFERENCES users(id),
    decision_notes TEXT,
    decided_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==========================================
-- 7. KNOWLEDGE BASE & CONTINUOUS LEARNING
-- ==========================================
CREATE TABLE knowledge_items (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    item_type TEXT NOT NULL CHECK (item_type IN (
        'resolved_bug', 'product_doc', 'historical_prd', 'business_rule', 'ai_correction'
    )),
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    tags JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_issue_id UUID REFERENCES issues(id),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    superseded_by UUID REFERENCES knowledge_items(id),
    embedding vector(1536), -- OpenAI text-embedding-3-small
    created_by UUID REFERENCES users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_knowledge_embedding ON knowledge_items USING ivfflat (embedding vector_cosine_ops) WITH (lists = 50);

-- ==========================================
-- 8. OBSERVABILITY, COST LEDGER & AUDIT TRAIL
-- ==========================================
CREATE TABLE agent_runs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    issue_id UUID NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    trigger_message_id UUID REFERENCES messages(id),
    model_used TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'circuit_broken')),
    iterations INT NOT NULL DEFAULT 0,
    prompt_tokens INT NOT NULL DEFAULT 0,
    completion_tokens INT NOT NULL DEFAULT 0,
    estimated_cost_usd NUMERIC(10,6) NOT NULL DEFAULT 0,
    latency_ms INT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);

CREATE TABLE tool_calls (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    agent_run_id UUID NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
    step_index INT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments JSONB NOT NULL,
    result_summary JSONB,
    status TEXT NOT NULL CHECK (status IN ('success', 'error', 'blocked_by_guardrail')),
    duration_ms INT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE audit_logs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    issue_id UUID REFERENCES issues(id) ON DELETE SET NULL,
    actor_type TEXT NOT NULL CHECK (actor_type IN ('user', 'ai_agent', 'system')),
    actor_id UUID REFERENCES users(id),
    action TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==========================================
-- 9. AI EVALUATION FRAMEWORK
-- ==========================================
CREATE TABLE eval_runs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    run_label TEXT NOT NULL,
    model_name TEXT NOT NULL,
    total_cases INT NOT NULL,
    passed_cases INT NOT NULL,
    avg_judge_score NUMERIC(4,2),
    total_cost_usd NUMERIC(10,6),
    avg_latency_ms INT,
    results JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

---

## 3. Sandbox Operational Schema (`sandbox-app/`)

Isolated SQLite / separate Postgres schema (`sandbox_ops`) used exclusively by **FinPulse Ops** so Nexus AI can run realistic root-cause SQL queries:
- `sandbox_ops.collections_payments` (`id`, `account_id`, `zone`, `amount`, `status` [`PAID`, `REFUNDED`, `REVERSED`], `collected_at`)
- `sandbox_ops.daily_rollups` (`rollup_date`, `zone`, `total_amount`, `tx_count`) — populated by the buggy aggregation job in Scenario 1
- `sandbox_ops.loan_accounts` (`id`, `customer_name`, `tier`, `principal_due`, `partial_paid`, `grace_period_days`, `late_fee`) — target for Scenario 5
- `sandbox_ops.dialer_call_logs` (`id`, `agent_id`, `customer_id`, `attempted_at`, `outcome`, `block_reason`) — records `CALL_BLOCKED_COMPLIANCE_WINDOW` for Scenario 3
- `sandbox-app/config/compliance_rules.json` — defines `"max_calling_hour_local": 19` and `"min_calling_hour_local": 8`
