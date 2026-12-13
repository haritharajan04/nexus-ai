# Nexus AI — 7-Hour MVP Implementation Checklist

**Stack:** Python 3.13, Streamlit, OpenAI API, SQLite, Pytest

- [x] Inspect assignment specifications and existing design docs
- [x] **1. Foundation & Config**: `.env.example`, `.gitignore`, `requirements.txt`, `pytest.ini`, `nexus_ai/config.py`, `nexus_ai/logging_config.py`, `nexus_ai/llm/policies.yaml`
- [x] **2. SQLite Persistence Layer**: Full schema (`users`, `issues`, `messages`, `classification_history`, `investigations`, `patch_attempts`, `prds`, `prd_versions`, `prd_conflicts`, `engineering_tasks`, `ticket_followups`, `approvals`, `knowledge_items`, `agent_runs`, `tool_calls`, `audit_logs`, `eval_runs`) + repository layer + seed data (`nexus_ai/db/`)
- [x] **3. Simulated Banking Collections Sandbox ("FinPulse Ops")**:
  - [x] Operational SQLite DB (`collections_payments`, `daily_rollups`, `loan_accounts`, `dialer_call_logs`, `notification_queue`) + structured JSON logs + `compliance_rules.json`
  - [x] **Bug 1 (Scenario 1)**: Collection dashboard rollup double-counting `REFUNDED` payments (`services/dashboard_service.py`)
  - [x] **Bug 2 (Scenario 5)**: Late fee calculation on partial payments with grace-period, VIP & ENTERPRISE SLA edge-case tests (`services/billing_service.py`)
  - [x] **Bug 3**: Collection CSV export failing to mask phone PII (`mask_pii=True`) & WhatsApp invalid-number handling (`services/export_service.py`)
  - [x] **Compliance Rule (Scenario 3)**: After-7-PM (19:00) outbound dialer block (`CALL_BLOCKED_COMPLIANCE_WINDOW`)
  - [x] Inspectable API layer (`sandbox_app/api.py`), clean `.baseline/` reset, and real `pytest` suite (`sandbox_app/tests/`)
- [x] **4. Security Guardrails, Real Backend Tools & OpenAI Orchestrator**:
  - [x] Read-only SQL parser, canonicalized path lock to `sandbox_app/`, prompt-injection framing, cost/iteration circuit breakers
  - [x] 19 real backend tools (`nexus_ai/agent/tools.py`) with Pydantic validation + real `pytest` subprocess execution + programmatic PR gating
  - [x] OpenAI API client (`nexus_ai/llm/openai_client.py`) with real tool calling, embeddings, retries, token/cost tracking
  - [x] Bounded ReAct orchestrator (`nexus_ai/agent/orchestrator.py`) + hybrid knowledge retriever (`nexus_ai/knowledge/retriever.py`)
- [x] **5. HITL Workflows & 5 Mandatory Scenarios**:
  - [x] Approval gates (`merge_pr`, `signoff_prd`, `resolve_conflict`, `config_change`, `escalation_ack`)
  - [x] Editable PRD versioning + conflict blocking (no silent overwrite)
  - [x] Requester validation (`Confirm Fixed` / `Reopen`), follow-up sweep, audit log
  - [x] One-click launchers & end-to-end support for all 5 mandatory scenarios
- [x] **6. Enterprise Streamlit Dashboard (7 Pages)**:
  - [x] Overview, AI Assistant, Bug Investigation, PRD Generator, Task Management, Knowledge Base, Evaluation
- [x] **7. Evaluation Suite (22 Cases), Tests & Documentation**:
  - [x] `eval/cases.json` (22 cases) + `eval/runner.py`
  - [x] `tests/` Pytest suite verifying DB, guardrails, real sandbox bugs/patches, PR blocking, PRD conflicts, and all 22 eval cases
  - [x] Updated `README.md` & `docs/ARCHITECTURE.md`
  - [x] Live run & verification of Streamlit app and Pytest suite
