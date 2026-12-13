# Nexus AI — Autonomous AI Product & Engineering Agent

**Nexus AI** is a functional enterprise MVP built with **Python, Streamlit, Ollama (`qwen2.5:3b` local default) / OpenAI API (hosted cloud option), SQLite, and Pytest**. It guides ambiguous natural-language product and engineering requests from multi-turn contextual clarification through 5-way LLM classification, real backend investigation, sandbox code patching, real `pytest` execution, mock PR review gates, editable versioned PRDs, stakeholder conflict detection, engineering task tracking, knowledge retrieval, and full audit history.

**Live Application URL:** `https://<your-app-name>.streamlit.app` *(placeholder — deploy via Streamlit Community Cloud following the steps below)*

---

## Key Features Implemented

- **Contextual Requirement Gathering & Persistent Memory**: Multi-turn, multi-stakeholder conversations stored in SQLite (`issues`, `messages`) with issue anchoring and cross-issue contamination guardrails.
- **Five-Way LLM Classification & Reclassification**: Classifies requests into `bug`, `new_feature`, `enhancement`, `config_or_ops`, or `duplicate` with confidence scores, rationale, evidence, and full `classification_history`.
- **Real Function / Tool Calling (19 Tools)**: Bounded ReAct loop (`max_iterations = 10`, capped at `4` for local Ollama `qwen2.5:3b`, `max_cost_usd = $0.50`, per-run tool deduplication, classification reuse, Pydantic validation, and persistent logging in `agent_runs` and `tool_calls`).
- **FinPulse Ops Banking Collections Sandbox (`sandbox_app/`)**:
  - **3 Reproducible Bugs**:
    1. `services/dashboard_service.py` — Collection rollup double-counts `REFUNDED` payments alongside `PAID` (Scenario 1).
    2. `services/billing_service.py` — Late fee calculation ignores `partial_paid`, with contractual `grace_period_days`, `VIP`, and `ENTERPRISE` SLA edge cases (Scenario 5).
    3. `services/export_service.py` — CSV export leaks unmasked phone numbers and `personal_email` when `mask_pii=True`.
  - **Compliance Enforcement**: `services/dialer_service.py` + `config/compliance_rules.json` enforce the 08:00 AM – 07:00 PM RBI/TRAI calling window (`CALL_BLOCKED_COMPLIANCE_WINDOW`) for Scenario 3.
  - **Real Investigation & Patching**: Read-only SQLite inspection (`query_sandbox_db`), structured JSON logs (`sandbox_logs.jsonl`), live API inspector (`sandbox_app/api.py`), code search/read, unified diff patching, real `pytest` execution, and mock PRs (**programmatically blocked** if tests fail; **no auto-deploy to production**).
- **Editable Versioned PRDs & Stakeholder Conflict Guard**: Immutable `prd_versions`, in-app PRD editing, acceptance criteria, success metrics, and `prd_conflicts` blocking silent overwrites when stakeholders disagree (e.g., Scenario 4).
- **RBAC Approvals, Task Tracking & Audit Log**: Role-gated approvals (`requester`, `pm`, `engineer`, `admin`), engineering task board, automated follow-up sweeps, requester Fix Validation (`Confirm Fixed` / `Reopen`), and append-only `audit_logs`.
- **Hybrid Knowledge Base & 22-Case Evaluation Suite**: Embedding + keyword retrieval prioritizing active `business_rule` and `ai_correction` entries while filtering outdated docs and unrelated issue feedback, plus 22 evaluation cases in `eval/cases.json`.

---

## Architecture & Technology Stack

- **Frontend / Dashboard**: Streamlit (`app.py`, 7 enterprise pages: Overview, AI Assistant, Bug Investigation, PRD Generator, Task Management, Knowledge Base, Evaluation) with `.streamlit/config.toml`.
- **LLM Layer (`nexus_ai/llm/openai_client.py`)**:
  - **Local Default**: Ollama (`/api/chat`, `qwen2.5:3b`, configurable `OLLAMA_BASE_URL`, `OLLAMA_NUM_CTX`, `OLLAMA_NUM_PREDICT`, `OLLAMA_KEEP_ALIVE`).
  - **Hosted Cloud Provider**: OpenAI / OpenAI-compatible Chat Completions & Embeddings (`gpt-4o` / `gpt-4o-mini` / optional `OPENAI_BASE_URL`), reading credentials strictly from environment variables / `.env` / Streamlit Secrets (`st.secrets`).
- **Agent Orchestrator & Guardrails (`nexus_ai/agent/`)**: Bounded tool-calling loop, read-only SQL guard, sandbox-only write lock, topic coherence guard, and PRD conflict guardrails.
- **Database (`nexus_ai/db/`)**: Zero-dependency Python `sqlite3` with 17 tables (`docs/DATABASE_SCHEMA.md`), automatically initialized and seeded on first startup (`seed_all()` + `ensure_sandbox_initialized()`).
- **Architecture Docs**: See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md).

---

## Project Structure

```text
nexus-ai/
├── app.py                        # Streamlit 7-page Enterprise Dashboard
├── .streamlit/config.toml        # Streamlit headless & UI configuration
├── .env.example                  # Environment variables template (no secrets)
├── requirements.txt              # Deployment & test Python dependencies
├── pytest.ini                    # Root Pytest configuration (testpaths = tests)
├── nexus_ai/
│   ├── config.py                 # Env, .env, and st.secrets configuration loader
│   ├── logging_config.py         # Structured console + file logging
│   ├── db/                       # Schema, 17-table repositories, automatic seeder
│   ├── llm/                      # Unified Ollama & OpenAI client wrapper + policies.yaml
│   ├── agent/                    # Orchestrator, 19 backend tools, safety guardrails
│   ├── knowledge/                # Hybrid KB retriever with staleness & issue filtering
│   ├── workflows/                # HITL approvals, conflict resolution, 5 scenario launchers
│   └── ui/                       # Sidebar & 7 Streamlit pages
├── sandbox_app/                  # FinPulse Ops banking collections sandbox & tests
├── eval/                         # 22 golden evaluation cases & runner
├── tests/                        # Unit, integration, guardrail, and scenario tests
└── docs/                         # ARCHITECTURE.md, DATABASE_SCHEMA.md, etc.
```

---

## Local Installation & Ollama Setup

### 1. Clone & Install Dependencies
```bash
git clone <your-github-repo-url>
cd nexus-ai
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Install & Start Local Ollama (`qwen2.5:3b`)
1. Install Ollama from [ollama.com](https://ollama.com) and start the local server (`ollama serve`).
2. Pull the default local model:
   ```bash
   ollama pull qwen2.5:3b
   ```
3. Confirm it responds on `http://localhost:11434` (`GET /api/tags`).

### 3. Configure Environment (`.env`)
Copy `.env.example` to `.env` (`.env` is gitignored — never commit secrets):
```bash
# Windows: copy .env.example .env
# macOS/Linux: cp .env.example .env
```

### 4. Initialize Database & Run Locally
The app auto-initializes both SQLite databases on first launch, or you can pre-seed explicitly:
```bash
python -m nexus_ai.db.seed
streamlit run app.py
```

---

## Cloud Deployment (GitHub + Streamlit Community Cloud)

Local SQLite databases (`data/nexus_ai.db`, `sandbox_app/data/sandbox_ops.db`) and `.env` are excluded from Git via `.gitignore`. On a fresh cloud container, `app.py` automatically creates and seeds both databases via `seed_all()` and `ensure_sandbox_initialized()`.

### Step 1: Push to GitHub
1. Create an empty repository on GitHub.
2. Verify `git status` contains no `.env`, `*.db`, `*.log`, or `.streamlit/secrets.toml`.
3. Commit and push to `main`:
   ```bash
   git add .
   git commit -m "Prepare Nexus AI for GitHub and Streamlit Community Cloud"
   git branch -M main
   git remote add origin https://github.com/<your-username>/<your-repo>.git
   git push -u origin main
   ```

### Step 2: Deploy on Streamlit Community Cloud
1. Go to [share.streamlit.io](https://share.streamlit.io) and click **Create app** -> **Yup, I have an app**.
2. Select your GitHub repository, branch `main`, and main file path `app.py`.
3. Open **Advanced settings -> Secrets** and configure a hosted LLM provider (local `localhost:11434` is not reachable from Streamlit Cloud):
   ```toml
   LLM_PROVIDER = "openai"
   OPENAI_API_KEY = "sk-your-real-openai-api-key"
   OPENAI_PRIMARY_MODEL = "gpt-4o"
   OPENAI_FAST_MODEL = "gpt-4o-mini"
   OPENAI_EMBEDDING_MODEL = "text-embedding-3-small"
   ```
   *(If using an OpenAI-compatible hosted endpoint, you may also set `OPENAI_BASE_URL = "https://..."`.)*
4. Click **Deploy!** and update the **Live Application URL** at the top of this README once assigned.

---

## Environment Variables & Secrets Reference

Values are read from environment variables / `.env` first, then `st.secrets` (never hardcoded or committed):

| Variable | Local Default | Cloud Recommendation | Description |
|---|---|---|---|
| `LLM_PROVIDER` | `ollama` | `openai` | Active inference provider (`ollama` or `openai`) |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | N/A | Local Ollama server endpoint |
| `OLLAMA_MODEL` | `qwen2.5:3b` | N/A | Local Ollama model name |
| `OPENAI_API_KEY` | *(empty placeholder)* | Required for Cloud | Hosted OpenAI / compatible API key |
| `OPENAI_BASE_URL` | *(empty / default OpenAI)* | Optional | Custom base URL for OpenAI-compatible APIs |
| `OPENAI_PRIMARY_MODEL` | `gpt-4o` | `gpt-4o` / `gpt-4o-mini` | Primary reasoning/tool-calling model |
| `OPENAI_FAST_MODEL` | `gpt-4o-mini` | `gpt-4o-mini` | Fast classification / judge model |
| `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` | `text-embedding-3-small` | Knowledge Base embedding model |
| `NEXUS_DB_PATH` | `data/nexus_ai.db` | `data/nexus_ai.db` | Relative path to app SQLite database |
| `SANDBOX_DB_PATH` | `sandbox_app/data/sandbox_ops.db` | `sandbox_app/data/sandbox_ops.db` | Relative path to FinPulse Ops sandbox DB |

---

## Automated Tests & Known Limitations

### Running Tests
```bash
pytest -v
pytest sandbox_app/tests -v
```

### Observed Test Status (Verified with Local Ollama `qwen2.5:3b`)
- Deterministic guardrails, 5 mandatory scenario workflows, editable PRDs, RBAC approvals, cross-issue contamination checks, and 22-case evaluation suite (`eval/cases.json`) pass under `pytest -v` (see latest run output; OpenAI-only live test skips cleanly unless `LLM_PROVIDER=openai` and a valid `OPENAI_API_KEY` are set).

### Known Limitations
- **Ephemeral Container Storage on Streamlit Cloud**: SQLite files (`data/nexus_ai.db`, `sandbox_app/data/sandbox_ops.db`) live on the container filesystem and reset when Streamlit Cloud restarts or sleeps the container.
- **No Local Ollama on Public Cloud**: `http://localhost:11434` is only available when running locally; Streamlit Community Cloud deployments must configure `OPENAI_API_KEY` (and `LLM_PROVIDER = "openai"`) in Streamlit Secrets.
- **Small Local Model Schema Variance**: When running locally on 3B-parameter models (`qwen2.5:3b`), tool calls are slower (~40–120s on CPU) and may occasionally retry structured arguments compared to hosted `gpt-4o` / `gpt-4o-mini`.

---

## Five Mandatory Demonstration Scenarios

From the **Overview** page, click **Launch Scenario** on any card (or submit requests directly in **AI Assistant**):
1. **Scenario 1 — Ambiguous Dashboard Bug (`bug`)**: West Zone dashboard totals (`120,000`) inflate settlement (`100,000`) by including `REFUNDED` payments (`20,000`). Agent inspects DB, logs, `/collections/dashboard`, and `services/dashboard_service.py`, patches to `status = 'PAID'`, runs `pytest`, and gates Mock PR behind Engineer approval.
2. **Scenario 2 — Ambiguous Agent Productivity Requirement (`new_feature`)**: Classifies as `new_feature`, clarifies post-call wrap-up bottlenecks, generates editable PRD v1, and creates PM sign-off + engineering tasks.
3. **Scenario 3 — After-7-PM Compliance / Config Issue (`config_or_ops`)**: Reclassifies from `bug` to `config_or_ops` using `dialer_service.py`, `compliance_rules.json` (`08:00 AM - 07:00 PM`), and RBI/TRAI Knowledge Base rules without weakening compliance (`CALL_BLOCKED_COMPLIANCE_WINDOW`).
4. **Scenario 4 — Conflicting Stakeholder Requirements (Conflict Guard)**: Detects stakeholder disagreement (Operations vs. Compliance), creates `prd_conflicts` + pending PM resolution gate, and blocks silent PRD overwrite or implementation task creation until resolved.
5. **Scenario 5 — Failed Autonomous Fix (`bug` / Escalation)**: Naive partial-payment late-fee patch fails `test_grace_period_waiver` / `test_enterprise_tier_discount`; `create_mock_pr` is blocked, sandbox reverts to `.baseline`, and `escalate_issue` assigns an engineer with diff and pytest evidence.
