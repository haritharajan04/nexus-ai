# Nexus AI — System, Agent, Security & Failure-Handling Architecture

---

## 1. High-Level System Architecture

Nexus AI separates the **Control Plane** (Streamlit 7-page Enterprise UI + Python Agent Orchestrator + SQLite State) from the **Execution Sandbox** (`sandbox_app/` — FinPulse Ops), ensuring the AI agent inspects real code, logs, databases, APIs, and Pytest results without ever risking unauthorized production mutations.

```mermaid
flowchart TB
    subgraph UI["Streamlit Enterprise Dashboard (app.py)"]
        P1["Overview & 5 Scenario Launchers"]
        P2["AI Assistant (Chat + Trace + Classification)"]
        P3["Bug Investigation (SQL + Logs + API + Code + Pytest + PR)"]
        P4["PRD Generator (Editable Versions + Conflict Resolver)"]
        P5["Task Management (Tasks + HITL Approvals + Audit)"]
        P6["Knowledge Base (Hybrid Search + Staleness)"]
        P7["Evaluation (22 Golden Cases + Cost/Latency)"]
    end

    subgraph ControlPlane["Python Control Plane (nexus_ai/)"]
        Orchestrator["Bounded ReAct Orchestrator (nexus_ai/agent/orchestrator.py)"]
        Tools["19 Backend Tools + Pydantic Schemas (nexus_ai/agent/tools.py)"]
        Guardrails["Code Guardrails (SQL Read-Only, Path Lock, PR Gate, Conflict Guard)"]
        HITL["HITL Workflows & RBAC (nexus_ai/workflows/hitl.py)"]
        Retriever["Hybrid Knowledge Retriever (Embeddings + Keyword/Tag)"]
    end

    subgraph DataLayer["SQLite Persistence (data/nexus_ai.db)"]
        DB_Workflow["Issues, Messages, Classifications, PRDs, Conflicts, Tasks, Approvals"]
        DB_Audit["Agent Runs, Tool Calls, Token/Cost Ledger, Audit Logs, Eval Runs"]
        DB_KB["Knowledge Items (Business Rules, Bugs, Docs, AI Corrections)"]
    end

    subgraph Sandbox["FinPulse Ops Banking Sandbox (sandbox_app/)"]
        SB_Services["Services: dashboard, dialer, billing, export (3 Reproducible Bugs)"]
        SB_API["Inspectable API Layer (sandbox_app/api.py)"]
        SB_DB["Operational DB (sandbox_ops.db)"]
        SB_Logs["Structured JSON Logs (sandbox_logs.jsonl)"]
        SB_Tests["Real Pytest Suite (sandbox_app/tests/) + .baseline/"]
    end

    LLM["LLM Provider: Ollama (qwen2.5:3b @ localhost:11434) / OpenAI (optional)"]

    UI --> Orchestrator
    UI --> HITL
    UI --> Sandbox
    Orchestrator <-->|"Function Calling & Token Usage"| LLM
    Orchestrator --> Tools
    Tools --> Guardrails
    Guardrails -->|"Authorized Read / Isolated Patch Only"| Sandbox
    Orchestrator <--> DataLayer
    Retriever <--> DB_KB
    HITL <--> DB_Workflow
```

---

## 2. AI Agent & Tool Architecture

### 2.1 Dynamic Decision-Making (No Hardcoded Questionnaire)
Instead of a rigid script, Nexus AI runs a **bounded ReAct Tool-Calling Loop** (`nexus_ai/agent/orchestrator.py`):
1. **Context Hydration & Prefix Caching:** Keeps the static `system_instructions` at `messages[0]` for Ollama KV-prefix reuse across turns/issues, and appends issue metadata, compact multi-stakeholder message history, classification state, active investigation/patch state, PRD versions/conflicts, and pre-loaded active `knowledge_items` right before the active user prompt.
2. **Dynamic Reasoning & Reuse:** The active LLM (`Ollama qwen2.5:3b` primary or OpenAI optional) decides per turn whether to ask targeted clarifying questions, run diagnostic tools (`query_sandbox_db`, `read_sandbox_logs`, `inspect_sandbox_config`, `inspect_sandbox_api`, `search_sandbox_code`, `read_sandbox_code`), classify or `reclassify_issue` (reusing unchanged classifications cleanly), propose/test/revert a patch, draft a PRD, flag a conflict, request HITL approval, or escalate. Duplicate read/classification calls within a run are deduplicated cleanly via `tool_result_cache`.
3. **Declarative Policy & Hardware Tuning:** System instructions, `temperature: 0.0`, iteration limits (`min(max_iterations, 4)` for local Ollama), cost budgets, and HITL gates live in `nexus_ai/llm/policies.yaml`, paired with Ollama settings (`OLLAMA_NUM_CTX=5120`, `OLLAMA_NUM_PREDICT=256`, `OLLAMA_KEEP_ALIVE=30m`) in `.env` / `nexus_ai/config.py`.

### 2.2 19 Real Backend Tools (`nexus_ai/agent/tools.py`)
- **Knowledge & Classification:** `search_knowledge`, `classify_issue`, `reclassify_issue`
- **Sandbox Inspection:** `query_sandbox_db`, `read_sandbox_logs`, `inspect_sandbox_config`, `inspect_sandbox_api`, `search_sandbox_code`, `read_sandbox_code`
- **Autonomous Patching & Verification:** `propose_sandbox_patch`, `run_sandbox_pytest`, `revert_sandbox_patch`, `create_mock_pr`
- **Product Management & Governance:** `generate_or_update_prd`, `flag_prd_conflict`, `create_engineering_task`, `request_approval`, `escalate_issue`, `record_ai_feedback`

---

## 3. Security, RBAC & Guardrails

1. **No Automatic Production Deployments:** `propose_sandbox_patch` can only modify `sandbox_app/services/*.py`. `create_mock_pr` creates a reviewable mock PR record + `engineer` approval gate and is **programmatically blocked** (`GuardrailViolationError`) unless the latest `run_sandbox_pytest` exited with code `0`.
2. **Read-Only SQL Guardrail:** `validate_readonly_sql` rejects non-`SELECT` statements, comments (`--`, `/*`), and multi-statements, and connects via SQLite `mode=ro` URI.
3. **Canonicalized Path Sandboxing:** `resolve_sandbox_path` canonicalizes paths with `Path.resolve()`, enforces containment within `SANDBOX_ROOT`, and blocks `.baseline/`, `config/compliance_rules.json`, and `tests/` from autonomous writes.
4. **Prompt Injection Framing:** External logs, DB rows, and user inputs are wrapped in `<UNTRUSTED_DATA>` delimiters inside prompts.
5. **RBAC Enforcement:** `requester`, `pm`, `engineer`, and `admin` permissions are enforced in `nexus_ai/workflows/hitl.py` on PR approvals, PRD sign-offs, and PRD conflict resolution.
6. **Immutable Audit Trail:** Every state transition, guardrail block, tool invocation, and approval decision is recorded in `audit_logs`.

---

## 4. Failure Handling & Recovery

| Failure Mode | Detection | Recovery Behavior |
|---|---|---|
| **Unreachable / Timed-out Ollama** | `LLMConnectionError` / `check_ollama_health()` | Clear UI/CLI connection error banner with `ollama serve` / model pull guidance; zero fake LLM output |
| **Missing / Invalid OpenAI Key** | `OpenAIConfigError` check before call | Clear UI error banner guiding `.env` or sidebar key entry; zero fake LLM output |
| **OpenAI 429 / Timeout / 5xx** | SDK exception | Error / retry handling in `OpenAIClientWrapper` with clear billing/rate-limit diagnostics |
| **Malformed Tool Args** | Pydantic `ValidationError` | Structured error returned to LLM to self-correct (`max_schema_retries = 2`) |
| **Loop / Cost Overrun** | `iteration >= max_iterations` or `cost >= $0.50` | Circuit breaker halts loop cleanly and preserves all partial traces |
| **Failing Patch (Scenario 5)** | `run_sandbox_pytest` exit code != 0 | `create_mock_pr` blocked; `revert_sandbox_patch` restores baseline; `escalate_issue` attaches diff + trace |
| **PRD Contradiction (Scenario 4)** | `detect_prd_contradiction` | Silent overwrite blocked; `prd_conflicts` + `pm` approval created |

---

## 5. Five Mandatory Demonstration Scenarios

1. **Scenario 1 — Ambiguous Dashboard Bug (`bug`)**: Diagnoses West Zone rollup inflation (`PAID + REFUNDED = 120,000.0` vs. `100,000.0`) via real DB/log/API/code tools, applies patch, passes real `pytest`, gates Mock PR behind Engineer approval + Requester validation.
2. **Scenario 2 — Ambiguous Agent Productivity Requirement (`new_feature`)**: Classifies unbuilt AI capability cleanly as `new_feature`, gathers bottleneck context via dynamic questioning, drafts versioned PRD v1 + metrics, creates PM approval + tasks.
3. **Scenario 3 — After-7-PM Compliance / Config Issue (`config_or_ops`)**: Verifies `CALL_BLOCKED_COMPLIANCE_WINDOW` in logs & `compliance_rules.json` + RBI/TRAI KB rule, reclassifies `bug` → `config_or_ops`, preserves policy intact.
4. **Scenario 4 — Conflicting Stakeholder Requirements (`enhancement` / Conflict Guard)**: Detects contradiction between Ops Lead and Compliance Lead PII rules, blocks silent PRD overwrite, opens `prd_conflicts` + PM resolution gate before PRD v2.
5. **Scenario 5 — Failed Autonomous Fix (`bug` / Escalation)**: Naive billing late-fee patch fails real `pytest` (`grace_period_days` / `ENTERPRISE` SLA tests), `create_mock_pr` stays blocked, baseline is restored via `revert_sandbox_patch`, and an Engineer escalation is created with diff + trace.
