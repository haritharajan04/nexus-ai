"""Dynamic bounded ReAct / OpenAI tool-calling orchestrator for Nexus AI."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from nexus_ai.agent.guardrails import is_topic_coherent_with_issue, wrap_untrusted_data
from nexus_ai.agent.tools import ToolContext, _filter_cross_issue_feedback, execute_tool, get_openai_tool_schemas
from nexus_ai.config import get_settings
from nexus_ai.db import repositories as repo
from nexus_ai.knowledge.retriever import find_similar_issues, search_knowledge_items
from nexus_ai.llm.openai_client import LLMConnectionError, OpenAIClientWrapper, OpenAIConfigError, load_policies
from nexus_ai.logging_config import logger


_IDEMPOTENT_RUN_TOOLS = {
    "search_knowledge",
    "query_sandbox_db",
    "read_sandbox_logs",
    "inspect_sandbox_config",
    "inspect_sandbox_api",
    "search_sandbox_code",
    "read_sandbox_code",
    "run_sandbox_pytest",
    "classify_issue",
    "reclassify_issue",
}
_SANDBOX_READ_TOOLS = {
    "query_sandbox_db",
    "read_sandbox_logs",
    "inspect_sandbox_config",
    "inspect_sandbox_api",
    "search_sandbox_code",
    "read_sandbox_code",
    "run_sandbox_pytest",
}
_DEEP_CODE_DB_TOOLS = {"query_sandbox_db", "search_sandbox_code", "read_sandbox_code"}
_EVIDENCE_TOOLS = _DEEP_CODE_DB_TOOLS | {"read_sandbox_logs", "inspect_sandbox_api", "run_sandbox_pytest"}
_UNEXECUTED_PROMISE_RE = re.compile(
    r"\b(?:i will|i'll|let(?:'s| us)|next,?\s*i will)\s+"
    r"(?:now\s+|start\s+by\s+|begin\s+by\s+|proceed\s+(?:with|to)\s+)?"
    r"(?:query|inspect|search|read|check|examine|verify|run)\b"
    r".*?\b(?:database|db|logs?|code|source|sandbox|pipeline|service|tests?|table)\b",
    re.IGNORECASE | re.DOTALL,
)
_INVESTIGATION_INTENT_RE = re.compile(
    r"\b(?:investigate|root cause|pipeline|dashboard code|source code|sandbox database|query_sandbox_db|read_sandbox_code|search_sandbox_code)\b",
    re.IGNORECASE,
)


def _needs_investigation_continuation(
    issue_id: str,
    latest_user_text: str,
    assistant_text: str,
    executed_tools: list[dict[str, Any]],
    db_path: Path | None,
) -> tuple[bool, str]:
    """Return True with a continuation directive if the agent promised tools or stopped at triage/config."""
    if _UNEXECUTED_PROMISE_RE.search(assistant_text or ""):
        return True, (
            "Do NOT describe future tool calls without calling them. Call ONE or TWO tools right now with REQUIRED non-empty arguments: "
            "query_sandbox_db(sql_query=\"SELECT zone, status, SUM(amount) AS total FROM collections_payments GROUP BY zone, status\"), "
            "search_sandbox_code(query=\"dashboard\"), read_sandbox_code(path=\"services/dashboard_service.py\"), and classify_issue/reclassify_issue."
        )

    if not _INVESTIGATION_INTENT_RE.search(latest_user_text or ""):
        return False, ""

    issue = repo.get_issue(issue_id, db_path=db_path)
    if issue and issue.get("status") == "resolved_autonomously":
        return False, ""

    executed_ok = {t["tool"] for t in executed_tools if t.get("status") == "success"}
    invs = repo.list_investigations(issue_id, db_path=db_path)
    inv = invs[0] if invs else {}
    has_db = bool(inv.get("db_findings")) or "query_sandbox_db" in executed_ok
    has_code = bool(inv.get("code_findings")) or "read_sandbox_code" in executed_ok

    if not (executed_ok & _EVIDENCE_TOOLS):
        return True, (
            "Investigation incomplete: you only ran classification/config tools without DB, log, or code inspection. "
            "Call tools with REQUIRED arguments NOW: read_sandbox_logs(service=\"dashboard_service\"), "
            "query_sandbox_db(sql_query=\"SELECT name FROM sqlite_master WHERE type='table'\"), "
            "search_sandbox_code(query=\"dashboard\"), and reclassify_issue if evidence proves a software bug."
        )

    if not (has_db and has_code):
        hints = []
        if not has_db:
            hints.append("query_sandbox_db(sql_query=\"SELECT zone, status, SUM(amount) AS total FROM collections_payments GROUP BY zone, status\")")
        if not has_code:
            hints.append("search_sandbox_code(query=\"rollup\") / read_sandbox_code(path=\"services/dashboard_service.py\")")
        return True, (
            f"Continue investigation before concluding by calling with valid arguments: {', '.join(hints)}. "
            "If evidence shows a defect, call reclassify_issue(new_category=\"bug\"), then write Findings, Root Cause, Recommended Fix, and Test Cases."
        )

    return False, ""


def _emit_progress(
    progress_callback: Callable[[str, dict[str, Any]], None] | None,
    phase: str,
    **payload: Any,
) -> None:
    if not progress_callback:
        return
    try:
        progress_callback(phase, payload)
    except Exception:
        pass


def _build_context_snapshot(issue_id: str, latest_user_text: str, db_path: Path | None = None, api_key: str | None = None) -> str:
    """Hydrate compact persistent issue state, PRD, investigation, and KB hits."""
    issue = repo.get_issue(issue_id, db_path=db_path)
    if not issue:
        return ""

    classifications = repo.list_classification_history(issue_id, db_path=db_path)
    invs = repo.list_investigations(issue_id, db_path=db_path)
    patches = repo.list_patch_attempts(issue_id, db_path=db_path)
    prd = repo.get_prd_for_issue(issue_id, db_path=db_path)
    conflicts = repo.list_prd_conflicts(issue_id, db_path=db_path)
    tasks = repo.list_engineering_tasks(issue_id, db_path=db_path)
    approvals = repo.list_approvals(issue_id=issue_id, db_path=db_path)
    kb_hits = search_knowledge_items(latest_user_text or issue["title"], top_k=5, api_key=api_key, db_path=db_path)
    kb_hits = _filter_cross_issue_feedback(kb_hits, issue, query_text=latest_user_text or "")[:3]
    similar_issues = find_similar_issues(
        f"{issue['title']} {latest_user_text or issue['initial_prompt']}",
        exclude_issue_id=issue_id,
        top_k=3,
        db_path=db_path,
    )

    cls_val = issue["current_classification"]
    cls_note = (
        " [ALREADY CLASSIFIED — reuse unless sandbox evidence contradicts]"
        if cls_val and cls_val != "unclassified"
        else ""
    )
    parts = [
        f"ANCHORED ISSUE (ALL actions/PRDs/conflicts/tasks MUST apply strictly to this issue ONLY): "
        f"{issue['issue_key']} (id={issue['id']}) | Title: {issue['title']} | Initial Request: {issue['initial_prompt']} | "
        f"Status: {issue['status']} | Current Classification: {cls_val} (conf={issue['classification_confidence']}){cls_note}",
    ]
    low_user = (latest_user_text or "").lower()
    has_conflict_keyword = any(w in low_user for w in ("conflict", "conflicting", "disagree"))
    has_competing_policies = ("operations" in low_user and "compliance" in low_user) and (
        "human approval" in low_user or "automatically" in low_user or "mask" in low_user
    )
    is_conflict_turn = (has_conflict_keyword and ("stakeholder" in low_user or ("operations" in low_user and "compliance" in low_user))) or has_competing_policies
    topic_coherent = True
    if latest_user_text and len(latest_user_text.split()) >= 6:
        topic_coherent, mismatch_reason = is_topic_coherent_with_issue(issue, prd, latest_user_text)
        if not topic_coherent:
            parts.append(
                f"TOPIC MISMATCH WARNING: Latest message appears unrelated to anchored issue {issue['issue_key']} "
                f"('{issue['title']}'). Reason: {mismatch_reason} Do NOT mix issues, search unrelated sandbox logs, "
                f"reclassify to config_or_ops, or attach conflicts/PRDs/tasks to {issue['issue_key']}; inform the user "
                f"to submit this separate request in its own dedicated issue thread via 'Create Issue'."
            )
    if is_conflict_turn and topic_coherent:
        parts.append(
            f"STAKEHOLDER CONFLICT WORKFLOW FOR {issue['issue_key']}: Extract both stakeholders' actual conflicting "
            "statements directly from the user's prompt and immediately call `flag_prd_conflict` with `section_key`, "
            "`existing_decision` (Operations' actual stated requirement), `existing_stakeholder` ('Operations'), "
            "`conflicting_requirement` (Compliance's actual stated requirement), `conflicting_stakeholder` ('Compliance'), "
            "and `ai_analysis` on THIS issue (keeping implementation blocked via `awaiting_approval` without generating "
            "`feature_task` items). Do NOT call `read_sandbox_logs` or `reclassify_issue(config_or_ops)`—sandbox logs "
            "do not resolve feature stakeholder disagreements."
        )
    if classifications:
        latest_c = classifications[-1]
        parts.append(f"LATEST CLASSIFICATION RATIONALE: {latest_c['rationale']}")
    if invs:
        parts.append(f"INVESTIGATION STATUS: {invs[0]['status']} | Hypothesis: {invs[0].get('root_cause_hypothesis') or 'None yet'}")
    if patches:
        p = patches[0]
        parts.append(
            f"LATEST PATCH ATTEMPT #{p['attempt_number']}: branch={p['branch_name']}, file={p['file_path']}, "
            f"test_passed={p['test_passed']}, pr_number={p['pr_number']}, pr_status={p['pr_status']}"
        )
    if prd and prd.get("versions"):
        v = prd["versions"][0]
        parts.append(
            f"ACTIVE PRD: '{prd['title']}' v{prd['current_version']} (status={prd['status']}). "
            f"Agreed decisions: {json.dumps(v.get('agreed_decisions', []), separators=(',', ':'))}"
        )
    if conflicts:
        open_c = [c for c in conflicts if c["status"] == "open"]
        if open_c:
            parts.append(f"OPEN PRD CONFLICTS ({len(open_c)}): {json.dumps(open_c, separators=(',', ':'))}")
    if tasks:
        parts.append(f"LINKED TASKS: {[t['task_key'] + ':' + t['status'] for t in tasks]}")
    if approvals:
        pending = [a for a in approvals if a["status"] == "pending"]
        if pending:
            parts.append(f"PENDING APPROVALS: {[a['approval_type'] + '(' + a['required_role'] + ')' for a in pending]}")
    if kb_hits:
        kb_summary = [{"type": k["item_type"], "title": k["title"], "content": k["content"][:120]} for k in kb_hits]
        parts.append(
            "PRE-LOADED KNOWLEDGE BASE MATCHES (do NOT repeat search_knowledge for same topic):"
            + json.dumps(kb_summary, separators=(",", ":"))
        )
    if similar_issues:
        parts.append(
            "SIMILAR EXISTING ISSUES (READ-ONLY — NEVER create tasks, conflicts, or PRDs on these keys):"
            + json.dumps(similar_issues, separators=(",", ":"))
        )

    return "\n".join(parts)


def run_agent_turn(
    issue_id: str,
    user_message: str,
    sender_user_id: str | None = None,
    sender_type: str = "user",
    sender_label: str | None = None,
    persist_user_message: bool = True,
    api_key: str | None = None,
    provider_override: str | None = None,
    model_override: str | None = None,
    db_path: Path | None = None,
    sandbox_db_path: Path | None = None,
    sandbox_logs_path: Path | None = None,
    llm_client: Any | None = None,
    progress_callback: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Execute one full bounded agent turn on an issue with persistent memory & tool calling."""
    settings = get_settings()
    policies = load_policies()
    agent_cfg = policies.get("agent", {})
    max_iterations = int(agent_cfg.get("max_iterations", settings.max_iterations))
    max_cost_usd = float(agent_cfg.get("max_cost_usd", settings.max_cost_usd))
    max_schema_retries = int(agent_cfg.get("max_schema_retries", 2))
    temperature = float(agent_cfg.get("temperature", 0.2))

    trigger_msg_id: str | None = None
    if persist_user_message:
        saved_msg = repo.add_message(
            issue_id=issue_id,
            sender_type=sender_type,
            content=user_message,
            sender_user_id=sender_user_id,
            sender_label=sender_label,
            db_path=db_path,
        )
        trigger_msg_id = saved_msg["id"]

    active_provider = settings.effective_provider(provider_override)
    chosen_model = model_override or settings.active_model(active_provider)
    run_id = repo.create_agent_run(
        issue_id=issue_id,
        model_used=chosen_model,
        trigger_message_id=trigger_msg_id,
        db_path=db_path,
    )

    client = llm_client or OpenAIClientWrapper(api_key=api_key, provider=active_provider)
    tool_ctx = ToolContext(
        issue_id=issue_id,
        api_key=api_key,
        db_path=db_path,
        sandbox_db_path=sandbox_db_path,
        sandbox_logs_path=sandbox_logs_path,
    )
    tool_schemas = get_openai_tool_schemas()

    # Build static-prefix message history so Ollama reuses KV cache across turns & issues
    system_prompt = policies.get("system_instructions", "You are Nexus AI.")
    context_snapshot = _build_context_snapshot(issue_id, user_message, db_path=db_path, api_key=api_key)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
    ]

    is_local_ollama = active_provider == "ollama" and llm_client is None
    history = repo.list_messages(issue_id, db_path=db_path)
    recent_history = history[-(8 if is_local_ollama else 20) :]
    history_msgs: list[dict[str, Any]] = []
    for idx, m in enumerate(recent_history):
        is_latest = idx == len(recent_history) - 1
        content = m["content"]
        if is_local_ollama and m["sender_type"] == "assistant" and not is_latest and len(content) > 350:
            content = content[:350] + "..."
        if m["sender_type"] == "assistant":
            history_msgs.append({"role": "assistant", "content": content})
        elif m["sender_type"] == "system":
            history_msgs.append({"role": "system", "content": content})
        else:
            label = m.get("sender_label") or m["sender_type"]
            history_msgs.append({"role": "user", "content": wrap_untrusted_data(label, content)})

    if history_msgs and history_msgs[-1]["role"] == "user":
        messages.extend(history_msgs[:-1])
        messages.append(
            {
                "role": "user",
                "content": f"CURRENT ISSUE STATE & KNOWLEDGE CONTEXT:\n{context_snapshot}\n\n{history_msgs[-1]['content']}",
            }
        )
    else:
        messages.extend(history_msgs)
        messages.append({"role": "user", "content": f"CURRENT ISSUE STATE & KNOWLEDGE CONTEXT:\n{context_snapshot}"})

    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_cost_usd = 0.0
    total_llm_ms = 0
    total_tool_ms = 0
    total_load_ms = 0
    total_prompt_eval_ms = 0
    total_eval_ms = 0
    schema_error_count = 0
    investigation_nudges = 0
    step_index = 0
    executed_tools: list[dict[str, Any]] = []
    tool_result_cache: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
    final_reply = ""
    run_status = "completed"
    error_message: str | None = None
    force_finalize_next = False
    t_start = time.perf_counter()

    investigation_mode = bool(_INVESTIGATION_INTENT_RE.search(user_message or "")) or (
        (repo.get_issue(issue_id, db_path=db_path) or {}).get("status") == "investigating"
    )
    effective_max_iterations = min(max_iterations, 6 if investigation_mode else 4) if is_local_ollama else max_iterations

    try:
        for iteration in range(1, effective_max_iterations + 1):
            if total_cost_usd >= max_cost_usd:
                run_status = "circuit_broken"
                final_reply = (
                    "Agent execution paused by cost circuit breaker "
                    f"(${total_cost_usd:.4f} >= ${max_cost_usd:.2f}). Progress so far has been saved."
                )
                break

            _emit_progress(progress_callback, "llm_start", iteration=iteration, max_iterations=effective_max_iterations, model=chosen_model)
            executed_ok = {t["tool"] for t in executed_tools if t.get("status") == "success"}
            can_finalize_investigation = not investigation_mode or bool(executed_ok & _DEEP_CODE_DB_TOOLS)
            # On final Ollama iteration or after duplicate/reused calls (once evidence gathered), disable tools for crisp reply
            should_drop_tools = is_local_ollama and executed_tools and (
                iteration == effective_max_iterations or (force_finalize_next and can_finalize_investigation)
            )
            use_tools = None if should_drop_tools else tool_schemas
            call_messages = list(messages)
            if use_tools is None and investigation_mode:
                ran_list = sorted(executed_ok) or ["none"]
                call_messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"TOOLS ACTUALLY EXECUTED IN THIS RUN: {ran_list}. "
                            "Write your final investigation summary citing ONLY those executed tool outputs. "
                            "Never claim to have queried DB or inspected code if that tool is not listed above "
                            "(state explicitly if root cause remains unknown). Include: Findings, Root Cause, Recommended Fix, and Test Cases."
                        ),
                    }
                )
            resp = client.chat_completion(
                messages=call_messages,
                tools=use_tools,
                model=chosen_model,
                temperature=temperature,
            )
            total_prompt_tokens += int(resp.get("prompt_tokens", 0))
            total_completion_tokens += int(resp.get("completion_tokens", 0))
            total_cost_usd += float(resp.get("estimated_cost_usd", 0.0))
            total_llm_ms += int(resp.get("latency_ms", 0))
            total_load_ms += int(resp.get("load_ms", 0))
            total_prompt_eval_ms += int(resp.get("prompt_eval_ms", 0))
            total_eval_ms += int(resp.get("eval_ms", 0))

            tool_calls = resp.get("tool_calls") or []
            assistant_text = resp.get("content") or ""
            _emit_progress(progress_callback, "llm_done", iteration=iteration, tool_calls=[tc["name"] for tc in tool_calls], latency_ms=int(resp.get("latency_ms", 0)))

            if not tool_calls:
                if use_tools is not None and iteration < effective_max_iterations and investigation_nudges < 2:
                    should_continue, directive = _needs_investigation_continuation(
                        issue_id=issue_id,
                        latest_user_text=user_message,
                        assistant_text=assistant_text,
                        executed_tools=executed_tools,
                        db_path=db_path,
                    )
                    if should_continue:
                        investigation_nudges += 1
                        messages.append({"role": "assistant", "content": assistant_text or "Proceeding with investigation."})
                        messages.append({"role": "user", "content": directive})
                        continue
                final_reply = assistant_text.strip() or "I have updated the issue state."
                break

            # Append assistant tool-call message
            assistant_msg_payload: dict[str, Any] = {
                "role": "assistant",
                "content": assistant_text or None,
                "tool_calls": [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": tc["arguments_raw"]},
                    }
                    for tc in tool_calls
                ],
            }
            messages.append(assistant_msg_payload)

            iteration_all_redundant = bool(tool_calls)
            iteration_had_schema_error = False
            for tc in tool_calls:
                step_index += 1
                try:
                    parsed_args = json.loads(tc["arguments_raw"]) if isinstance(tc["arguments_raw"], str) else tc["arguments_raw"]
                except Exception:
                    parsed_args = {"raw": str(tc["arguments_raw"])[:300]}

                canon_args = json.dumps(parsed_args or {}, sort_keys=True, ensure_ascii=False, default=str)
                cache_key = (tc["name"], canon_args)
                is_cached = tc["name"] in _IDEMPOTENT_RUN_TOOLS and cache_key in tool_result_cache

                _emit_progress(progress_callback, "tool_start", step=step_index, tool=tc["name"], cached=is_cached)
                if is_cached:
                    status, result = tool_result_cache[cache_key]
                    dur_ms = 0
                else:
                    t_tool = time.perf_counter()
                    status, result = execute_tool(tc["name"], tc["arguments_raw"], tool_ctx)
                    dur_ms = int((time.perf_counter() - t_tool) * 1000)
                    total_tool_ms += dur_ms
                    if tc["name"] in ("propose_sandbox_patch", "revert_sandbox_patch"):
                        tool_result_cache = {k: v for k, v in tool_result_cache.items() if k[0] not in _SANDBOX_READ_TOOLS}
                    elif tc["name"] in _IDEMPOTENT_RUN_TOOLS and status == "success":
                        tool_result_cache[cache_key] = (status, result)

                if not (is_cached or (isinstance(result, dict) and result.get("reused") is True)):
                    iteration_all_redundant = False

                repo.record_tool_call(
                    agent_run_id=run_id,
                    step_index=step_index,
                    tool_name=tc["name"],
                    arguments=parsed_args,
                    result_summary=result,
                    status=status,
                    duration_ms=dur_ms,
                    db_path=db_path,
                )
                executed_tools.append(
                    {"step": step_index, "tool": tc["name"], "status": status, "duration_ms": dur_ms, "result": result, "cached": is_cached}
                )
                _emit_progress(progress_callback, "tool_done", step=step_index, tool=tc["name"], status=status, duration_ms=dur_ms, cached=is_cached)

                if status == "error" and "Invalid arguments" in str(result.get("error", "")):
                    logger.warning("Tool schema error for %s: %s", tc["name"], result.get("error"))
                    iteration_had_schema_error = True
                    iteration_all_redundant = False

                max_tool_chars = 900 if is_local_ollama else 8000
                if is_cached:
                    tool_payload_str = json.dumps(
                        {"cached": True, "tool": tc["name"], "note": "Already executed with identical arguments in this turn; use earlier result."},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                else:
                    tool_payload_str = json.dumps(result, ensure_ascii=False, default=str, separators=(",", ":"))[:max_tool_chars]
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": tool_payload_str,
                    }
                )

            if iteration_had_schema_error:
                schema_error_count += 1
                if schema_error_count > max_schema_retries:
                    run_status = "circuit_broken"
                    final_reply = "Stopped after repeated tool schema errors. Please review the Agent Trace."
                    break

            force_finalize_next = iteration_all_redundant

            if run_status == "circuit_broken":
                break

            if iteration == effective_max_iterations and not final_reply:
                run_status = "circuit_broken"
                final_reply = (
                    "Reached maximum autonomous reasoning iterations. All investigation findings and tool traces "
                    "have been saved; please review or provide further input."
                )
                break

    except (OpenAIConfigError, LLMConnectionError) as exc:
        run_status = "failed"
        error_message = str(exc)
        raise
    except Exception as exc:
        run_status = "failed"
        error_message = str(exc)
        logger.exception("Agent run failed for issue %s", issue_id)
        final_reply = f"An error occurred during agent execution: {exc}"
    finally:
        total_latency_ms = int((time.perf_counter() - t_start) * 1000)
        repo.complete_agent_run(
            run_id=run_id,
            status=run_status,
            iterations=step_index,
            prompt_tokens=total_prompt_tokens,
            completion_tokens=total_completion_tokens,
            estimated_cost_usd=round(total_cost_usd, 6),
            latency_ms=total_latency_ms,
            error_message=error_message,
            db_path=db_path,
        )

    saved_assistant = repo.add_message(
        issue_id=issue_id,
        sender_type="assistant",
        sender_label="Nexus AI Agent",
        content=final_reply,
        metadata={"agent_run_id": run_id, "tools_called": [t["tool"] for t in executed_tools]},
        db_path=db_path,
    )

    total_wall_ms = int((time.perf_counter() - t_start) * 1000)
    _emit_progress(progress_callback, "complete", status=run_status, latency_ms=total_wall_ms)
    return {
        "agent_run_id": run_id,
        "status": run_status,
        "reply": final_reply,
        "message_id": saved_assistant["id"],
        "tools_executed": executed_tools,
        "prompt_tokens": total_prompt_tokens,
        "completion_tokens": total_completion_tokens,
        "estimated_cost_usd": round(total_cost_usd, 6),
        "latency_ms": total_wall_ms,
        "timings": {
            "llm_ms": total_llm_ms,
            "tool_ms": total_tool_ms,
            "load_ms": total_load_ms,
            "prompt_eval_ms": total_prompt_eval_ms,
            "eval_ms": total_eval_ms,
        },
    }
