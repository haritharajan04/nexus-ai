# Nexus AI — Project Plan

**Assignment:** Autonomous AI Product & Engineering Agent  
**Project Name:** Nexus AI  
**Target Stack:** Next.js (App Router), React, TypeScript, Tailwind CSS | Python FastAPI | PostgreSQL / Supabase (`pgvector`) | OpenAI API (Function / Tool Calling)

---

## 1. Assignment Analysis & Requirements Mapping

Business and operations teams frequently submit vague, incomplete, and ambiguous requests (e.g., *"The dashboard is not working"*, *"Collection numbers are not matching"*, *"We need AI to improve agent productivity"*). Today, product managers and engineers spend excessive time clarifying context, checking logs/databases, writing PRDs, and chasing follow-ups.

**Nexus AI** is an AI-native Product & Engineering Operations platform that takes end-to-end ownership of incoming natural-language requests—from ambiguity resolution to classification, autonomous bug investigation/patching (in an isolated sandbox), PRD authoring, conflict detection, human-in-the-loop (HITL) approvals, engineering ticket tracking, and post-delivery validation.

### Requirement Coverage Matrix

| Assignment Pillar | Core Capabilities Required | How Nexus AI Solves It |
|---|---|---|
| **A. Intelligent Requirement Gathering** | Understand intent, detect missing context, ask contextual follow-ups, challenge assumptions, remember history, avoid redundancy, know when info is sufficient. **No rigid questionnaire.** | Dynamic LLM context-sufficiency evaluator (`assess_context`) inside an agentic loop that inspects conversation memory + knowledge base before deciding whether to ask a targeted question, run a diagnostic tool, or advance state. |
| **B. Intelligent Classification** | Classify into Bug, New Feature, Enhancement, Config/Operational Issue, or Duplicate. Explain rationale and **revisit classification** when new evidence emerges. | Structured `classify_issue` tool storing rationale, confidence score, and evidence pointers in `classification_history`. Re-evaluated automatically whenever investigation tools or new user messages contradict prior assumptions. |
| **C. Autonomous Bug Resolution** | Investigate logs, APIs, DB, and code before creating a ticket; reproduce; identify root cause; propose/implement fix; run tests; open PR for review; escalate if unresolved. **No unauthorized prod changes.** | Isolated **Sandbox Target App ("FinPulse Ops")** integrated via read/write tools (`query_sandbox_db`, `read_sandbox_logs`, `search_codebase`, `propose_patch`, `run_sandbox_tests`, `create_pull_request`). Fixes stay on isolated git branches behind an explicit HITL Approval Gate. |
| **D. Autonomous Product Requirement Management** | Act like a PM: uncover business problem, affected users, impact, existing capabilities, alternatives, edge cases; produce implementation-ready PRD, acceptance criteria, metrics, stakeholder approval, and engineering tickets. **Evolve PRD without silent overwrite.** | Versioned `prds` + `prd_versions` schema. Multi-stakeholder input is checked against agreed sections via `detect_prd_conflicts`; contradictions create `prd_conflicts` records requiring explicit stakeholder/PM resolution before merging a new version. |
| **E. Ownership & Follow-ups** | Track tickets, identify blockers/dependencies, follow up with stakeholders, track pending approvals, notify requester, validate fix against original problem, reopen if unsuccessful, maintain audit log. | Background follow-up scheduler + `ticket_followups` + `validate_resolution` workflow. Completed tickets enter `pending_validation` where the requester or automated check confirms resolution; failed validation reopens the issue with context. |
| **F. Knowledge & Continuous Learning** | Leverage resolved bugs, docs, historical PRDs, duplicates, org business rules, AI mistake feedback, conflicting/outdated info. | Hybrid semantic + metadata search (`pgvector` + PostgreSQL) across `knowledge_items` tagged by type (`resolved_bug`, `business_rule`, `product_doc`, `historical_prd`, `ai_correction`) with `is_active` / `superseded_by` staleness handling. |
| **Technical Expectations** | Multi-conversation context, dynamic decisions, tool calling, persistent state, HITL, RBAC, observability, failure recovery, AI evaluation, latency/cost awareness. | Stateful FastAPI agent orchestrator backed by Postgres, 4-role RBAC, full `agent_runs` + `tool_calls` trace & USD cost ledger, bounded retry/escalation, and an automated `eval/` benchmark suite. |

---

## 2. Sandbox Target Domain: "FinPulse Ops"

To make bug investigation, code patching, test execution, and compliance verification genuinely real (rather than mocked LLM text), Nexus AI integrates with **FinPulse Ops**, a realistic internal Collections & Dialer Operations micro-application housed in `sandbox-app/` within the repository:

1. **Collection Dashboard Module**: FastAPI endpoints + Postgres/SQLite operational tables (`collections`, `payments`, `agents`, `daily_rollups`) with an intentional timezone/aggregation/refund-deduction bug for **Scenario 1**.
2. **Outbound Dialer & Compliance Config**: Calling hours policy config (`compliance_rules.json` / `org_policies` table enforcing the 7:00 PM TRAI/regulatory calling cutoff) and dialer logs for **Scenario 3**.
3. **WhatsApp & Notification Service + Report Exporter**: Background job stubs, logs, and API handlers supporting general assignment examples and unseen evaluation prompts.
4. **Automated Pytest Suite (`sandbox-app/tests/`)**: Real tests that Nexus AI executes after proposing a patch—including regression/edge-case tests that deliberately fail on naive fixes for **Scenario 5**.

---

## 3. Frontend Page Plan (Next.js App Router + TypeScript + Tailwind CSS)

Design direction: Clean, high-signal operational workspace (dark/light neutral slate palette, clear status badges, split-pane conversation + live agent reasoning/artifact inspector).

| Route | Page Name | Primary Roles | Key UI Components & Capabilities |
|---|---|---|---|
| `/` | **Workspace Overview & Issue Queue** | All authenticated users | KPI cards (auto-resolved %, pending approvals, avg resolution cost/latency), filterable issue list (status, classification, priority, owner), quick "+ Report Problem" CTA, demo scenario quick-launchers. |
| `/issues/new` | **Natural Language Intake** | Requester, PM, Engineer, Admin | Frictionless natural-language prompt box (no rigid forms!), optional attachments/metadata, immediate handoff into live streaming agent conversation. |
| `/issues/[id]` | **Issue Command Center (Core Workspace)** | All (scoped by RBAC) | **Left Pane:** Multi-turn streaming chat supporting multiple stakeholders tagging into the same issue, inline clarification prompts, and requester validation buttons ("Confirm Fixed" / "Reopen Issue").<br>**Right Pane (Tabbed Inspector):**<br>1. *Classification & Reasoning* (history timeline + reclassification diffs)<br>2. *Investigation & Sandbox* (logs, SQL query results, root cause, code diff viewer, pytest output, PR card)<br>3. *PRD & Conflicts* (versioned Markdown PRD, acceptance criteria, side-by-side conflict resolution cards)<br>4. *Tickets & Follow-ups* (linked tasks, blockers, SLA timers)<br>5. *Agent Trace* (live tool calls, latency, tokens, cost). |
| `/approvals` | **Human-in-the-Loop (HITL) Approval Queue** | PM, Engineer, Admin | Pending approval cards for: (a) PR Merge / Patch Application, (b) PRD Stakeholder Sign-off, (c) PRD Conflict Resolution, (d) Config/Policy Override. Approve / Reject with mandatory feedback reason (fed back into Knowledge Base). |
| `/knowledge` | **Knowledge Base & Business Rules** | PM, Engineer, Admin (Read-only for Requester) | Searchable repository of org business rules (e.g., 7 PM Dialer Policy), resolved bugs, historical PRDs, and human-corrected AI decisions. Ability to deprecate outdated docs or add rules. |
| `/evaluations` | **AI Evaluation, Cost & Observability** | Engineer, Admin | Run golden eval suite on demand, view accuracy metrics (classification, root cause, conflict detection, groundedness), latency & OpenAI token cost breakdown per model tier and issue. |
| `/sandbox` | **Sandbox Target App Inspector** | Engineer, Admin | Live view of FinPulse Ops health, sandbox database state, recent logs, git branches/PRs created by Nexus AI, and "Reset Sandbox State" button for clean demos. |
| `/login` | **Authentication & Role Switcher (Demo Mode)** | Public | Email/password login (Supabase Auth / JWT) plus quick demo persona switcher (`Ops User`, `Product Manager`, `Senior Engineer`, `Admin`) for assignment evaluation. |

---

## 4. Backend API Plan (Python FastAPI)

Base prefix: `/api/v1`. All endpoints enforce JWT auth and RBAC dependency injection (`require_role(...)`).

### 4.1 Auth & Users
- `POST /auth/login` — Authenticate user and return JWT + role profile.
- `POST /auth/demo-switch` — (Dev/demo mode only) Switch between seeded personas to demonstrate multi-stakeholder & RBAC workflows.
- `GET /auth/me` — Current user profile and permissions.

### 4.2 Issues & Conversations
- `POST /issues` — Create a new issue from natural language; triggers initial async/streaming agent run.
- `GET /issues` — List issues with filters (`status`, `classification`, `assigned_role`, `search`).
- `GET /issues/{issue_id}` — Full issue detail (metadata, latest classification, investigation summary, linked PRD, tickets, approvals).
- `POST /issues/{issue_id}/messages` — Post a user or secondary stakeholder message; returns **SSE stream** (`text/event-stream`) emitting `thinking_step`, `tool_call`, `tool_result`, `classification_update`, `prd_update`, `conflict_detected`, `approval_requested`, and `assistant_message`.
- `POST /issues/{issue_id}/validate` — Original requester marks delivered fix as `verified` (closes issue) or `failed` (reopens issue with reason).

### 4.3 Classification, Investigation & Sandbox Actions
- `GET /issues/{issue_id}/classifications` — Full classification & reclassification audit history.
- `GET /issues/{issue_id}/investigations` — Root cause analyses, sandbox logs/DB evidence, patch diffs, and pytest outputs.
- `POST /issues/{issue_id}/re-investigate` — Trigger manual or feedback-driven re-investigation.

### 4.4 PRDs, Conflicts & Engineering Tickets
- `GET /issues/{issue_id}/prds` — Fetch all PRD versions for an issue + diff view metadata.
- `GET /issues/{issue_id}/conflicts` — List detected stakeholder contradictions (`open`, `resolved`).
- `POST /conflicts/{conflict_id}/resolve` — PM/Admin selects winning option or merged resolution; creates new PRD version without erasing history.
- `GET /tickets` & `PATCH /tickets/{ticket_id}` — List/update engineering tickets, blockers, and status; triggers AI follow-up notifications.

### 4.5 Approvals & Follow-ups (HITL)
- `GET /approvals` — List pending/completed approval requests filtered by role.
- `POST /approvals/{approval_id}/decide` — Approve or reject (`merge_pr`, `signoff_prd`, `config_change`, `escalation_ack`) with comments; logs to `audit_logs` and resumes agent workflow.
- `POST /followups/run` — Trigger scheduled/manual follow-up sweep for stale tickets, pending approvals, or unanswered clarifications.

### 4.6 Knowledge Base, Sandbox & Evaluations
- `GET /knowledge` / `POST /knowledge` / `PATCH /knowledge/{id}` — Manage knowledge items, mark outdated/superseded, record AI correction feedback.
- `GET /sandbox/status` / `POST /sandbox/reset` — Inspect or reset FinPulse Ops sandbox DB, git branch, and fault toggles (for live failure demos).
- `GET /evaluations/runs` / `POST /evaluations/run` — Execute benchmark test suite across scenarios + edge cases and view scores, latency, and cost metrics.
- `GET /observability/traces/{issue_id}` & `GET /observability/metrics` — Tool call traces, token usage, cost, and error rates.

---

## 5. Mandatory Demonstration Scenario Workflows

### Scenario 1: Ambiguous Bug
**Input:** *"The collection dashboard is showing incorrect numbers."*
1. **Gathering Context:** Agent recognizes high ambiguity (which metric? which date range/branch? what expected vs actual number?) and asks 2–3 concise, non-scripted clarifying questions while simultaneously checking `search_knowledge` for recent collection issues.
2. **Investigation:** Once user specifies *"Today's total recovered amount looks ~20% higher than settlement reports for West Zone"*, agent invokes `classify_issue` (`bug`, high confidence) -> `query_sandbox_db` (compares `payments` vs `daily_rollups`) -> `read_sandbox_logs` -> `search_codebase` on `sandbox-app/services/dashboard.py`.
3. **Root Cause & Fix:** Discovers aggregation query double-counts reversed/refunded transactions (`status IN ('PAID', 'REFUNDED')` instead of `status = 'PAID'`).
4. **Validation & HITL:** Agent runs `propose_patch` on isolated branch `fix/collection-rollup`, runs `run_sandbox_tests` (all pass), calls `create_pull_request`, and creates an Engineer `approval` request. Original requester is notified of progress; issue closes only after Engineer approves PR and requester validates dashboard numbers.

### Scenario 2: Ambiguous Requirement
**Input:** *"We need AI to improve agent productivity."*
1. **Challenging Assumptions:** Agent acts as a PM—does NOT jump to proposing a generic chatbot. It asks targeted questions: What bottleneck is hurting productivity today (call prep, post-call wrap-up notes, finding customer history, manual dialer switching)? Which metric defines "productivity" (AHT, calls/hour, recovery rate)?
2. **Discovery & Alternatives:** Searches `product_docs` and `historical_prds` for existing dialer/CRM capabilities. Challenges whether full generative AI is needed vs. simpler workflow automation + AI call summarization.
3. **PRD Generation:** Once user identifies *"Agents spend 4 minutes after every call summarizing notes and checking payment history"*, agent generates a versioned, implementation-ready PRD (`v1`) with: Problem Statement, Affected Personas, Proposed Solution & Evaluated Alternatives, Edge Cases (PII redaction, hallucinated summaries), Acceptance Criteria, and Success Metrics (e.g., reduce post-call wrap-up time by 40%).
4. **Approval & Tickets:** Requests PM/Ops stakeholder approval (`signoff_prd`). Upon approval, breaks PRD into actionable engineering tickets (Backend Summarizer API, UI Wrap-up Panel, PII Filter) and tracks them.

### Scenario 3: Incorrect Initial Classification
**Input:** *"The system is not allowing agents to call customers after 7 PM. Please fix this."*
1. **Initial Hypothesis:** Surface framing ("not allowing... Please fix this") initially looks like a `bug` or `config_issue`. Agent logs initial provisional classification (`bug`, low-to-medium confidence, marked `needs_verification`) OR investigates before locking classification.
2. **Evidence Gathering:** Agent calls `read_sandbox_logs` (sees `CALL_BLOCKED_COMPLIANCE_WINDOW`), `inspect_config` (`compliance_rules.json` -> `max_calling_hour_local: 19:00`), and `search_knowledge` (finds org business rule: *"RBI/TRAI Collection Guidelines prohibit outbound collection calls between 7:00 PM and 8:00 AM"*).
3. **Reclassification:** Agent invokes `reclassify_issue` from `bug` -> `configuration_or_operational_issue` (specifically: intentional compliance policy enforcement), logs explicit evidence and explanation in `classification_history`.
4. **Resolution:** Explains clearly to the requester why calling is blocked after 7 PM, confirms system is functioning as designed, checks if the user actually needs a *timezone mapping fix* (e.g., customer in different timezone) or a *dashboard tooltip/error message enhancement*, and closes or converts cleanly without touching compliance logic.

### Scenario 4: Conflicting Information
**Setup:** Stakeholder A (Operations Lead) and Stakeholder B (Compliance / Finance Lead) contribute to the same feature request (e.g., *"Export customer collection reports"* or *"Auto-dialer retry policy"*).
1. **Agreed Baseline:** Stakeholder A provides requirements -> Agent generates PRD `v1` (e.g., *"Allow Ops Managers to export full customer phone numbers and payment logs to CSV without masking"*), which receives initial agreement.
2. **Contradictory Input:** Stakeholder B replies in the same issue thread: *"Finance/Compliance policy requires all exported CSVs to mask customer phone numbers and exclude personal email addresses."*
3. **Conflict Detection:** Agent runs `detect_prd_conflicts` before updating the PRD. It detects a direct contradiction against agreed PRD `v1` Section "Data & Security Requirements".
4. **Safe Handling:** Agent **does NOT silently overwrite** `v1`. It creates a `prd_conflicts` record (`status: open`) capturing Stakeholder A's agreed clause, Stakeholder B's conflicting requirement, and relevant org compliance rules; notifies both stakeholders and requests an HITL conflict decision.
5. **Resolution:** Once PM/Admin resolves the conflict in `/approvals` or the PRD Conflicts tab (e.g., adopting masked export + audit log), agent writes PRD `v2` preserving decision provenance (`supersedes v1 via Conflict #...`).

### Scenario 5: Failed Autonomous Resolution
**Setup:** User reports a bug in Sandbox App (e.g., *"Late fee calculation is wrong for partial payments"* or *"Dialer queue prioritization skips VIP accounts"*).
1. **Investigation & First Fix Attempt:** Agent inspects logs and code, forms a root-cause hypothesis, and uses `propose_patch` to modify sandbox code on branch `fix/late-fee`.
2. **Test Failure:** Agent executes `run_sandbox_tests`. Pytest returns failures (`2 failed, 5 passed` — e.g., agent's fix solved partial payments but broke grace-period waivers).
3. **Recovery & Re-evaluation:** Agent MUST NOT create a PR or mark resolved. It calls `revert_or_update_patch`, inspects the failing test assertions, explicitly logs why its initial assumption was flawed in `investigations`, and either attempts one bounded refined fix (with explicit retry limit = 2) or recognizes architectural/business-rule ambiguity.
4. **Graceful Escalation:** When tests still fail (or business rule is unclear), agent changes issue status to `escalated_to_engineering`, creates an engineering ticket containing complete investigation context (reproduction steps, failed diff, pytest trace, invalidated hypothesis, and open questions), and notifies both the Engineer and the original requester.

---

## 6. Seven-Day Implementation Plan

| Day | Focus Area | Concrete Deliverables & Milestones |
|---|---|---|
| **Day 1** | **Foundation, Repo & Database** | Initialize monorepo (`frontend/`, `backend/`, `sandbox-app/`, `eval/`, `docs/`), Docker Compose / local Postgres + `pgvector` setup, SQLAlchemy/Alembic migrations for all schema tables, seed RBAC users & org knowledge/compliance rules. |
| **Day 2** | **Sandbox Target App ("FinPulse Ops")** | Build realistic FinPulse Ops FastAPI service + SQLite/Postgres tables + structured logs + `compliance_rules.json` + `pytest` suite with intentional bugs/traps matching Scenarios 1, 3, and 5 (plus WhatsApp & report export endpoints). |
| **Day 3** | **Backend Core & AI Agent Orchestrator** | Build FastAPI auth/RBAC, issue CRUD, OpenAI tool-calling orchestrator loop with persistent state, SSE streaming, token/cost tracking, and core tools (`assess_context`, `classify_issue`, `reclassify_issue`, `search_knowledge`). |
| **Day 4** | **Autonomous Bug & PRD Tooling** | Implement sandbox investigation/patch/test/PR tools (`query_sandbox_db`, `read_sandbox_logs`, `search_codebase`, `propose_patch`, `run_sandbox_tests`, `create_pull_request`) and PM tools (`generate_prd`, `detect_prd_conflicts`, `create_ticket`, `request_approval`). |
| **Day 5** | **Frontend Workspace (Next.js + Tailwind)** | Build Login/Persona Switcher, Issue Queue (`/`), Natural Language Intake (`/issues/new`), and Issue Command Center (`/issues/[id]`) with real-time SSE chat, Classification timeline, Sandbox diff/test viewer, and PRD/Conflict viewer. |
| **Day 6** | **HITL Approvals, Follow-ups, Knowledge & Evals UI** | Build `/approvals`, `/knowledge`, `/evaluations`, `/sandbox` pages; implement follow-up/validation/reopen loop; build `eval/` harness with 15+ golden test cases covering Scenarios 1–5 + failure/adversarial cases. |
| **Day 7** | **End-to-End Hardening, Failure Testing & Demo** | Run full eval suite & record metrics; test deliberate failures (OpenAI timeout, bad patch, conflicting stakeholders); polish `README.md`, setup scripts, Decision Log, Known Limitations doc, and record demonstration video. |

---

## 7. Initial Decision Log & Known Scope Boundaries

### Key Architectural Decisions Considered
1. **Custom Python Agent Loop (OpenAI Function Calling) vs. Heavy Agent Frameworks (LangGraph/CrewAI):**
   - *Chosen:* Lightweight, explicit Python orchestrator over OpenAI Chat Completions / Responses tool-calling API.
   - *Why:* Assignment explicitly states *"We are interested in how you solve the problem, not how many frameworks you use"* and requires explaining architectural trade-offs and modifying a core workflow live during evaluation. An explicit loop gives total control over state transitions, cost/latency budgeting, conflict guards, and trace logging.
2. **Isolated Local Sandbox App (`sandbox-app/`) vs. External GitHub/Jira Mocks:**
   - *Chosen:* Real local FastAPI + DB + git branch + pytest sandbox (`sandbox-app/`) alongside simulated PR objects in Postgres.
   - *Why:* Allows genuine code search, real SQL inspection, real file patching, and real `pytest` execution during live evaluation without external network flakiness or API rate limits.
3. **PostgreSQL + `pgvector` vs. Separate Vector DB (Pinecone/Chroma):**
   - *Chosen:* Single PostgreSQL / Supabase instance with `pgvector`.
   - *Why:* Eliminates infrastructure sprawl, keeps transactional workflow state and semantic knowledge embeddings in ACID-consistent joins, and simplifies deployment.

### Known Limitations (Planned & Documented)
- **Sandbox Scope:** Autonomous patching operates strictly within `sandbox-app/` via local git branches rather than live external GitHub repositories (easily extensible via GitHub REST/App adapter).
- **Simulated External Notifications:** Stakeholder follow-up emails/Slack pings are persisted and surfaced in-app via the Follow-up & Notification Center rather than dispatching live emails/WhatsApp messages.
- **Single-Language Sandbox Execution:** Autonomous test runner currently targets Python (`pytest`) services inside `sandbox-app/`.
