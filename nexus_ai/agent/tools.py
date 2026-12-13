"""Real backend tool implementations, Pydantic validation, and OpenAI schemas."""

from __future__ import annotations

import ast
import difflib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from nexus_ai.agent.guardrails import (
    GuardrailViolationError,
    detect_prd_contradiction,
    resolve_sandbox_path,
    validate_issue_anchor,
    validate_issue_topic_coherence,
    validate_readonly_sql,
)
from nexus_ai.config import PROJECT_ROOT, SANDBOX_ROOT, get_settings
from nexus_ai.db import repositories as repo
from nexus_ai.knowledge.retriever import find_similar_issues, search_knowledge_items
from sandbox_app.api import dispatch_api_request, list_api_endpoints
from sandbox_app.seed_sandbox import BASELINE_DIR, SANDBOX_DB_PATH, SANDBOX_LOGS_PATH, ensure_baseline_snapshot


# ==========================================
# PYDANTIC ARGUMENT MODELS
# ==========================================

CATEGORY_ALIASES = {
    "config": "config_or_ops",
    "configuration": "config_or_ops",
    "config_issue": "config_or_ops",
    "configuration_or_operational_issue": "config_or_ops",
    "compliance": "config_or_ops",
    "ops": "config_or_ops",
    "operational": "config_or_ops",
    "policy": "config_or_ops",
    "feature": "new_feature",
    "feature_request": "new_feature",
    "new feature": "new_feature",
    "improve": "enhancement",
    "improvement": "enhancement",
    "ui_enhancement": "enhancement",
    "optimization": "enhancement",
    "defect": "bug",
    "bug_fix": "bug",
    "error": "bug",
    "dup": "duplicate",
    "duplicate_issue": "duplicate",
    "existing_issue": "duplicate",
}


def _coerce_optional_str(v: Any) -> str | None:
    if v is None or str(v).strip().lower() in ("", "none", "null"):
        return None
    return str(v).strip()


def _coerce_str_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [ln.strip() for ln in v.splitlines() if ln.strip()] or ([v.strip()] if v.strip() else [])
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [str(v)]


def _coerce_category(v: Any) -> Any:
    if isinstance(v, str):
        low = v.strip().lower()
        return CATEGORY_ALIASES.get(low, low)
    return v


def _coerce_confidence(v: Any) -> Any:
    try:
        num = float(v)
        if 1.0 < num <= 100.0:
            return round(num / 100.0, 4)
        return num
    except Exception:
        return v


class SearchKnowledgeArgs(BaseModel):
    query: str
    item_types: list[str] | None = None
    top_k: int = Field(default=5, ge=1, le=10)


class ClassifyIssueArgs(BaseModel):
    category: Literal["bug", "new_feature", "enhancement", "config_or_ops", "duplicate"] = Field(
        description="Allowed: bug, new_feature, enhancement, config_or_ops, duplicate (never 'unclassified')."
    )
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    rationale: str = "Classified based on available context and evidence."
    evidence: list[str] = Field(default_factory=list)
    duplicate_of_issue_key: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _v_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            out = dict(data)
            if "category" not in out:
                for alt in ("new_classification", "new_category"):
                    if alt in out and out[alt] is not None:
                        out["category"] = out[alt]
                        break
            if "rationale" not in out and out.get("reason"):
                out["rationale"] = out["reason"]
            return out
        return data

    @field_validator("category", mode="before")
    @classmethod
    def _v_cat(cls, v: Any) -> Any:
        return _coerce_category(v)

    @field_validator("confidence", mode="before")
    @classmethod
    def _v_conf(cls, v: Any) -> Any:
        return _coerce_confidence(v)

    @field_validator("evidence", mode="before")
    @classmethod
    def _v_ev(cls, v: Any) -> list[str]:
        return _coerce_str_list(v)

    @field_validator("duplicate_of_issue_key", mode="before")
    @classmethod
    def _v_dup(cls, v: Any) -> str | None:
        return _coerce_optional_str(v)


class ReclassifyIssueArgs(BaseModel):
    new_category: Literal["bug", "new_feature", "enhancement", "config_or_ops", "duplicate"] = Field(
        description="Allowed: bug, new_feature, enhancement, config_or_ops, duplicate (never 'unclassified')."
    )
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    reason: str = "Reclassified after inspecting sandbox evidence."
    evidence: list[str] = Field(default_factory=list)
    duplicate_of_issue_key: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _v_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            out = dict(data)
            if "new_category" not in out:
                for alt in ("new_classification", "category"):
                    if alt in out and out[alt] is not None:
                        out["new_category"] = out[alt]
                        break
            if "reason" not in out and out.get("rationale"):
                out["reason"] = out["rationale"]
            return out
        return data

    @field_validator("new_category", mode="before")
    @classmethod
    def _v_cat(cls, v: Any) -> Any:
        return _coerce_category(v)

    @field_validator("confidence", mode="before")
    @classmethod
    def _v_conf(cls, v: Any) -> Any:
        return _coerce_confidence(v)

    @field_validator("evidence", mode="before")
    @classmethod
    def _v_ev(cls, v: Any) -> list[str]:
        return _coerce_str_list(v)

    @field_validator("duplicate_of_issue_key", mode="before")
    @classmethod
    def _v_dup(cls, v: Any) -> str | None:
        return _coerce_optional_str(v)


class QuerySandboxDBArgs(BaseModel):
    sql_query: str = Field(description="Read-only SELECT SQL query (e.g., SELECT name FROM sqlite_master WHERE type='table').")

    @model_validator(mode="before")
    @classmethod
    def _v_sql_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "sql_query" not in data:
            out = dict(data)
            for alt in ("query", "sql"):
                if out.get(alt):
                    out["sql_query"] = out[alt]
                    break
            return out
        return data


class ReadSandboxLogsArgs(BaseModel):
    service: str | None = None
    level: str | None = None
    query: str | None = None
    limit: int = Field(default=20, ge=1, le=100)


class InspectConfigArgs(BaseModel):
    config_key: str | None = None


class InspectSandboxAPIArgs(BaseModel):
    method: str = "GET"
    path: str = Field(
        default="/catalog",
        description="API route from /catalog (/catalog, /health, /collections/dashboard, /dialer/call, /billing/late-fee, /exports/collections.csv). Never pass file paths.",
    )
    params: dict[str, Any] = Field(default_factory=dict)


class SearchCodebaseArgs(BaseModel):
    query: str = Field(description="Required search term or filename (e.g., 'rollup' or 'dashboard_service').")
    path_prefix: str = "services"


class ReadCodeFileArgs(BaseModel):
    path: str = Field(description="Required relative sandbox file path (e.g., 'services/dashboard_service.py').")
    start_line: int = Field(default=1, ge=1)
    end_line: int = Field(default=200, ge=1)

    @model_validator(mode="before")
    @classmethod
    def _v_path_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "path" not in data:
            out = dict(data)
            for alt in ("file_path", "file"):
                if out.get(alt):
                    out["path"] = out[alt]
                    break
            return out
        return data


class ProposePatchArgs(BaseModel):
    branch_name: str
    file_path: str
    new_content: str
    hypothesis: str


class RunSandboxPytestArgs(BaseModel):
    test_path: str = "sandbox_app/tests"


class RevertPatchArgs(BaseModel):
    branch_name: str
    file_path: str


class CreateMockPRArgs(BaseModel):
    branch_name: str = ""
    title: str
    summary: str = ""
    test_evidence: str = ""


class GenerateOrUpdatePRDArgs(BaseModel):
    title: str
    problem_statement: str
    affected_users: str
    proposed_solution: str
    alternatives_considered: str
    edge_cases: str
    dependencies: str = ""
    unanswered_questions: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    success_metrics: list[str] = Field(default_factory=list)
    agreed_decisions: list[dict[str, str]] = Field(default_factory=list)
    change_summary: str = "Generated/updated PRD from stakeholder context"

    @field_validator("acceptance_criteria", "success_metrics", mode="before")
    @classmethod
    def _v_lists(cls, v: Any) -> list[str]:
        return _coerce_str_list(v)


class FlagPRDConflictArgs(BaseModel):
    section_key: str = "proposed_solution"
    existing_decision: str
    existing_stakeholder: str = "Operations Lead"
    conflicting_requirement: str
    conflicting_stakeholder: str = "Compliance / Finance Lead"
    ai_analysis: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("section_key"):
            for k in ("section", "prd_section", "topic"):
                if out.get(k):
                    out["section_key"] = str(out[k])
                    break
        if not out.get("existing_decision"):
            for k in ("current_decision", "existing_requirement", "operations_requirement", "decision_a", "position_a"):
                if out.get(k):
                    out["existing_decision"] = str(out[k])
                    break
        if not out.get("conflicting_requirement"):
            for k in ("new_requirement", "opposing_requirement", "compliance_requirement", "requirement", "conflict_description", "conflict", "description", "decision_b", "position_b"):
                if out.get(k):
                    out["conflicting_requirement"] = str(out[k])
                    break
        return out


class CreateEngineeringTaskArgs(BaseModel):
    title: str
    description: str
    task_type: Literal["bug_escalation", "feature_task", "config_change"] = "feature_task"
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    blockers: list[str] = Field(default_factory=list)


class RequestApprovalArgs(BaseModel):
    approval_type: Literal["merge_pr", "signoff_prd", "resolve_conflict", "config_change", "escalation_ack"]
    required_role: Literal["pm", "engineer", "admin"]
    summary: str
    target_id: str | None = None


class EscalateIssueArgs(BaseModel):
    reason: str
    investigation_summary: str
    failed_attempts: str = ""
    recommended_owner_role: Literal["engineer", "pm", "admin"] = "engineer"


class RecordAIFeedbackArgs(BaseModel):
    title: str
    correction_note: str
    tags: list[str] = Field(default_factory=list)


# ==========================================
# TOOL CONTEXT & EXECUTION
# ==========================================

class ToolContext:
    """Runtime context passed into every tool execution."""

    def __init__(
        self,
        issue_id: str,
        api_key: str | None = None,
        db_path: Path | None = None,
        sandbox_db_path: Path | None = None,
        sandbox_logs_path: Path | None = None,
    ) -> None:
        self.issue_id = issue_id
        self.api_key = api_key
        self.db_path = db_path
        self.sandbox_db_path = sandbox_db_path or SANDBOX_DB_PATH
        self.sandbox_logs_path = sandbox_logs_path or SANDBOX_LOGS_PATH


def _filter_cross_issue_feedback(
    hits: list[dict[str, Any]],
    current_issue: dict[str, Any] | None,
    query_text: str = "",
) -> list[dict[str, Any]]:
    """Filter foreign-issue ai_correction records and domain-unrelated sandbox business rules."""
    if not current_issue:
        return hits
    cur_id = current_issue.get("id")
    cur_key = str(current_issue.get("issue_key") or "").upper()
    combined_q = f"{current_issue.get('title', '')} {current_issue.get('initial_prompt', '')} {query_text or ''}".lower()

    mentions_calling_hours = any(
        k in combined_q for k in ("7 pm", "7pm", "19:00", "7:00", "after 7", "dialer", "calling window", "calling hours", "evening", "outbound call")
    )
    mentions_csv_pii = any(
        k in combined_q for k in ("csv", "export", "mask", "unmask", "phone", "personal_email", "pii")
    )

    filtered: list[dict[str, Any]] = []
    for item in hits:
        itype = item.get("item_type")
        if itype == "ai_correction":
            src = item.get("source_issue_id")
            item_txt = f"{item.get('title', '')} {item.get('content', '')}".lower()
            found_keys = {k.upper() for k in re.findall(r"\bNX-\d+\b", item_txt, re.I)}
            foreign_keys = found_keys - ({cur_key} if cur_key else set())
            if foreign_keys or (src and cur_id and src != cur_id):
                continue
            tags = {str(t).lower() for t in item.get("tags", [])}
            if ((tags & {"7pm", "19:00", "calling_window", "dialer"}) or "7 pm" in item_txt) and not mentions_calling_hours:
                continue
            if ((tags & {"csv", "masking"}) or "csv export" in item_txt) and not mentions_csv_pii:
                continue
        elif itype == "business_rule":
            tags = {str(t).lower() for t in item.get("tags", [])}
            if (tags & {"7pm", "19:00", "calling_window"}) and not mentions_calling_hours:
                continue
            if (tags & {"csv", "masking"}) and not mentions_csv_pii:
                continue
        filtered.append(item)
    return filtered


def _tool_search_knowledge(ctx: ToolContext, args: SearchKnowledgeArgs) -> dict[str, Any]:
    issue = repo.get_issue(ctx.issue_id, db_path=ctx.db_path)
    hits = search_knowledge_items(
        query=args.query,
        item_types=args.item_types,
        top_k=args.top_k,
        include_inactive=False,
        api_key=ctx.api_key,
        db_path=ctx.db_path,
    )
    hits = _filter_cross_issue_feedback(hits, issue, query_text=args.query)
    similar_issues = find_similar_issues(args.query, exclude_issue_id=ctx.issue_id, top_k=3, db_path=ctx.db_path)
    return {"count": len(hits), "items": hits, "similar_existing_issues": similar_issues}


def _resolve_duplicate_issue_id(duplicate_key: str | None, db_path: Path | None) -> str | None:
    if not duplicate_key:
        return None
    dup_issue = repo.get_issue(duplicate_key, db_path=db_path)
    return dup_issue["id"] if dup_issue else None


def _try_reuse_classification(
    issue_id: str,
    target_category: str,
    dup_id: str | None,
    db_path: Path | None,
) -> dict[str, Any] | None:
    """Reuse existing classification when category matches and issue context has not changed."""
    issue = repo.get_issue(issue_id, db_path=db_path)
    if not issue or issue.get("current_classification") != target_category or target_category == "unclassified":
        return None
    if dup_id and issue.get("duplicate_of_issue_id") != dup_id:
        return None
    history = repo.list_classification_history(issue_id, db_path=db_path)
    if not history:
        return None
    latest_cls = history[-1]
    cls_ts = latest_cls.get("created_at") or ""
    msgs = repo.list_messages(issue_id, db_path=db_path)
    if any((m.get("created_at") or "") > cls_ts for m in msgs if m.get("sender_type") in ("user", "stakeholder")):
        return None
    invs = repo.list_investigations(issue_id, db_path=db_path)
    if any((inv.get("updated_at") or "") > cls_ts for inv in invs):
        return None
    return {
        "id": latest_cls["id"],
        "previous_classification": target_category,
        "new_classification": target_category,
        "confidence": latest_cls["confidence"],
        "rationale": latest_cls["rationale"],
        "evidence": latest_cls.get("evidence", []),
        "reused": True,
    }


def _investigation_evidence_summary(issue_id: str, db_path: Path | None) -> tuple[bool, bool, bool]:
    invs = repo.list_investigations(issue_id, db_path=db_path)
    if not invs:
        return False, False, False
    inv = invs[0]
    return bool(inv.get("log_findings")), bool(inv.get("db_findings")), bool(inv.get("code_findings"))


def _attach_investigation_next_action(
    res: dict[str, Any],
    category: str,
    issue_id: str,
    db_path: Path | None,
) -> None:
    has_logs, has_db, has_code = _investigation_evidence_summary(issue_id, db_path)
    msgs = repo.list_messages(issue_id, db_path=db_path)
    latest_text = " ".join((m.get("content") or "") for m in msgs[-3:]).lower()
    is_conflict_context = any(w in latest_text for w in ("conflict", "conflicting", "disagree")) and (
        "stakeholder" in latest_text or ("operations" in latest_text and "compliance" in latest_text)
    )
    if is_conflict_context and category in ("new_feature", "enhancement"):
        res["next_action"] = (
            "Stakeholder conflict context: record both positions via flag_prd_conflict, keep implementation "
            "blocked (awaiting_approval), and do NOT call read_sandbox_logs or reclassify to config_or_ops."
        )
        return
    if category == "config_or_ops" and not (has_logs or has_db or has_code) and not is_conflict_context:
        res["next_action"] = (
            "No sandbox logs, DB, or code evidence inspected yet. Do NOT assume config_or_ops from keywords "
            "like 'pipeline' or 'dashboard'—execute read_sandbox_logs, query_sandbox_db, search_sandbox_code, "
            "or read_sandbox_code now and reclassify to bug if code/DB shows a defect."
        )
    elif category == "bug" and not (has_db and has_code):
        res["next_action"] = (
            "Classification is 'bug', but full DB/code evidence is still missing. Execute query_sandbox_db, "
            "search_sandbox_code, and read_sandbox_code (plus read_sandbox_logs if needed) before summarizing."
        )
    elif category in ("new_feature", "enhancement") and not repo.get_prd_for_issue(issue_id, db_path=db_path):
        res["next_action"] = (
            "Reply directly to the user with 2-3 numbered clarifying questions ending in '?' "
            "to scope requirements before generating a PRD. Do not mention sandbox patches or PRs."
        )


def _tool_classify_issue(ctx: ToolContext, args: ClassifyIssueArgs) -> dict[str, Any]:
    dup_id = _resolve_duplicate_issue_id(args.duplicate_of_issue_key, ctx.db_path)
    reused = _try_reuse_classification(ctx.issue_id, args.category, dup_id, ctx.db_path)
    if reused is not None:
        _attach_investigation_next_action(reused, args.category, ctx.issue_id, ctx.db_path)
        return reused
    res = repo.record_classification(
        issue_id=ctx.issue_id,
        new_classification=args.category,
        confidence=args.confidence,
        rationale=args.rationale,
        evidence=args.evidence,
        changed_by="ai_agent",
        duplicate_of_issue_id=dup_id,
        db_path=ctx.db_path,
    )
    if args.category in ("bug", "config_or_ops"):
        repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="investigating")
    _attach_investigation_next_action(res, args.category, ctx.issue_id, ctx.db_path)
    return res


def _tool_reclassify_issue(ctx: ToolContext, args: ReclassifyIssueArgs) -> dict[str, Any]:
    dup_id = _resolve_duplicate_issue_id(args.duplicate_of_issue_key, ctx.db_path)
    reused = _try_reuse_classification(ctx.issue_id, args.new_category, dup_id, ctx.db_path)
    if reused is not None:
        _attach_investigation_next_action(reused, args.new_category, ctx.issue_id, ctx.db_path)
        return reused
    res = repo.record_classification(
        issue_id=ctx.issue_id,
        new_classification=args.new_category,
        confidence=args.confidence,
        rationale=args.reason,
        evidence=args.evidence,
        changed_by="ai_agent",
        duplicate_of_issue_id=dup_id,
        db_path=ctx.db_path,
    )
    if args.new_category == "config_or_ops":
        repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="resolved_autonomously")
    elif args.new_category == "bug":
        repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="investigating")
    _attach_investigation_next_action(res, args.new_category, ctx.issue_id, ctx.db_path)
    return res


def _tool_query_sandbox_db(ctx: ToolContext, args: QuerySandboxDBArgs) -> dict[str, Any]:
    safe_sql = validate_readonly_sql(args.sql_query, issue_id=ctx.issue_id, db_path=ctx.db_path)
    db_file = ctx.sandbox_db_path.resolve()
    conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(safe_sql).fetchmany(50)
        result_rows = [dict(r) for r in rows]
    finally:
        conn.close()

    inv = repo.get_or_create_investigation(ctx.issue_id, db_path=ctx.db_path)
    findings = inv["db_findings"] + [{"query": safe_sql, "row_count": len(result_rows), "sample": result_rows[:5]}]
    repo.update_investigation(inv["id"], db_path=ctx.db_path, db_findings=findings)
    return {"row_count": len(result_rows), "rows": result_rows}


def _tool_read_sandbox_logs(ctx: ToolContext, args: ReadSandboxLogsArgs) -> dict[str, Any]:
    if not ctx.sandbox_logs_path.exists():
        return {"count": 0, "entries": []}
    matched: list[dict[str, Any]] = []
    with open(ctx.sandbox_logs_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if args.service and entry.get("service") != args.service:
                continue
            if args.level and str(entry.get("level", "")).upper() != args.level.upper():
                continue
            if args.query and args.query.lower() not in json.dumps(entry).lower():
                continue
            matched.append(entry)
    entries = matched[-args.limit :]
    inv = repo.get_or_create_investigation(ctx.issue_id, db_path=ctx.db_path)
    findings = inv["log_findings"] + entries[-5:]
    repo.update_investigation(inv["id"], db_path=ctx.db_path, log_findings=findings)
    return {"count": len(entries), "entries": entries}


def _tool_inspect_config(ctx: ToolContext, args: InspectConfigArgs) -> dict[str, Any]:
    cfg_path = resolve_sandbox_path("config/compliance_rules.json", allow_write=False, issue_id=ctx.issue_id, db_path=ctx.db_path)
    with open(cfg_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if args.config_key and args.config_key in data:
        return {"key": args.config_key, "value": data[args.config_key], "config": data}
    return {"config": data}


def _tool_inspect_sandbox_api(ctx: ToolContext, args: InspectSandboxAPIArgs) -> dict[str, Any]:
    """Validate API routes against the real catalog or execute an in-process sandbox API call."""
    raw = (args.path or "").strip()
    split = urlsplit(raw)
    clean_path = (split.path or "/").strip()
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    if len(clean_path) > 1:
        clean_path = clean_path.rstrip("/")

    merged_params = dict(parse_qsl(split.query)) if split.query else {}
    merged_params.update(args.params or {})

    catalog = list_api_endpoints()
    valid_routes = [f"{ep['method']} {ep['path']}" for ep in catalog]

    if clean_path == "/catalog":
        return {"endpoints": catalog}

    path_l = clean_path.lower()
    if "sandbox_app" in path_l or "/services/" in path_l or path_l.endswith((".py", ".json")):
        raise ValueError(
            f"'{args.path}' is a filesystem/module path, not a sandbox HTTP API endpoint. "
            "Use search_sandbox_code or read_sandbox_code for files in sandbox_app/, "
            f"or call inspect_sandbox_api with path='/catalog'. Valid routes: {valid_routes}. "
            "Note: requested new features are not expected to exist in sandbox_app yet."
        )

    res = dispatch_api_request(args.method, clean_path, merged_params, db_path=ctx.sandbox_db_path)
    if isinstance(res, dict) and res.get("status_code") == 404:
        body = res.get("body") if isinstance(res.get("body"), dict) else {"error": str(res.get("body"))}
        res["body"] = {
            **body,
            "valid_endpoints": valid_routes,
            "hint": "Do not invent endpoints. Call '/catalog' to inspect implemented routes; an unbuilt new_feature has no sandbox endpoint yet.",
        }
    return res


def _tool_search_codebase(ctx: ToolContext, args: SearchCodebaseArgs) -> dict[str, Any]:
    """Search sandbox source/config files by line substring, filename/path, or multi-word tokens."""
    prefix_path = resolve_sandbox_path(args.path_prefix or ".", allow_write=False, issue_id=ctx.issue_id, db_path=ctx.db_path)
    query_l = args.query.strip().lower()
    if not query_l:
        return {"count": 0, "matches": []}

    raw_targets = (
        [prefix_path]
        if prefix_path.is_file()
        else sorted(list(prefix_path.rglob("*.py")) + list(prefix_path.rglob("*.json")))
    )
    targets = [p for p in raw_targets if ".baseline" not in p.parts and "__pycache__" not in p.parts]

    exact_hits: list[dict[str, Any]] = []
    file_records: list[tuple[str, list[str]]] = []
    for p in targets:
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        rel = p.relative_to(SANDBOX_ROOT).as_posix()
        rel_l = rel.lower()
        file_records.append((rel, lines))

        line_matched = False
        for idx, line in enumerate(lines, start=1):
            if query_l in line.lower():
                exact_hits.append({"file": rel, "line": idx, "snippet": line.strip()})
                line_matched = True
                if len(exact_hits) >= 25:
                    return {"count": len(exact_hits), "matches": exact_hits}
        if not line_matched and query_l in rel_l and lines:
            exact_hits.append({"file": rel, "line": 1, "snippet": f"[path match] {lines[0].strip()}"})
            if len(exact_hits) >= 25:
                return {"count": len(exact_hits), "matches": exact_hits}

    if exact_hits:
        return {"count": len(exact_hits), "matches": exact_hits}

    # Multi-word / path+symbol fallback (e.g., "dashboard_service rollup"):
    # match query tokens across (relative path + file contents), ranking full-file & multi-token line hits first.
    tokens = list(dict.fromkeys(t for t in re.findall(r"[a-z0-9_.-]+", query_l) if len(t) >= 2))
    if not tokens:
        return {"count": 0, "matches": []}

    scored_hits: list[tuple[int, int, str, int, str]] = []
    for rel, lines in file_records:
        rel_l = rel.lower()
        full_l = "\n".join(lines).lower()
        matched_in_file = [t for t in tokens if (t in rel_l or t in full_l)]
        if not matched_in_file:
            continue
        path_tokens = {t for t in matched_in_file if t in rel_l}
        content_tokens = [t for t in matched_in_file if t not in path_tokens] or matched_in_file

        matched_line = False
        for idx, line in enumerate(lines, start=1):
            line_l = line.lower()
            line_token_hits = sum(1 for t in content_tokens if t in line_l)
            if line_token_hits > 0:
                scored_hits.append((len(matched_in_file), line_token_hits, rel, idx, line.strip()))
                matched_line = True
        if not matched_line and path_tokens and lines:
            scored_hits.append((len(matched_in_file), 0, rel, 1, f"[path match] {lines[0].strip()}"))

    scored_hits.sort(key=lambda item: (-item[0], -item[1], item[2], item[3]))
    matches = [{"file": rel, "line": idx, "snippet": snippet} for _, _, rel, idx, snippet in scored_hits[:25]]
    return {"count": len(matches), "matches": matches}


def _tool_read_code_file(ctx: ToolContext, args: ReadCodeFileArgs) -> dict[str, Any]:
    target = resolve_sandbox_path(args.path, allow_write=False, issue_id=ctx.issue_id, db_path=ctx.db_path)
    if not target.exists() or not target.is_file():
        return {"error": f"File not found: {args.path}"}
    lines = target.read_text(encoding="utf-8").splitlines()
    start = max(1, args.start_line)
    end = min(len(lines), args.end_line)
    numbered = [f"{i}: {lines[i - 1]}" for i in range(start, end + 1)]
    rel = target.relative_to(SANDBOX_ROOT).as_posix()

    inv = repo.get_or_create_investigation(ctx.issue_id, db_path=ctx.db_path)
    code_findings = inv["code_findings"]
    if rel not in [c.get("file") for c in code_findings if isinstance(c, dict)]:
        code_findings.append({"file": rel, "lines_inspected": f"{start}-{end}"})
        repo.update_investigation(inv["id"], db_path=ctx.db_path, code_findings=code_findings)

    return {"file": rel, "start_line": start, "end_line": end, "content": "\n".join(numbered)}


def _tool_propose_patch(ctx: ToolContext, args: ProposePatchArgs) -> dict[str, Any]:
    ensure_baseline_snapshot()
    target = resolve_sandbox_path(args.file_path, allow_write=True, issue_id=ctx.issue_id, db_path=ctx.db_path)
    if not target.exists():
        return {"error": f"Target file does not exist: {args.file_path}"}

    old_text = target.read_text(encoding="utf-8")
    rel = target.relative_to(SANDBOX_ROOT).as_posix()

    # Keep backup in .baseline if missing
    backup = BASELINE_DIR / rel
    if not backup.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup)

    diff_lines = list(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            args.new_content.splitlines(keepends=True),
            fromfile=f"a/sandbox_app/{rel}",
            tofile=f"b/sandbox_app/{rel}",
        )
    )
    diff_text = "".join(diff_lines)
    if not diff_text.strip():
        return {"error": "Proposed patch produced an empty diff."}

    if target.suffix == ".py":
        try:
            compile(args.new_content, f"sandbox_app/{rel}", "exec")
            old_tree = ast.parse(old_text)
            new_tree = ast.parse(args.new_content)
        except SyntaxError as exc:
            return {
                "error": (
                    f"Patch rejected without modifying sandbox_app/{rel}: invalid Python syntax at line "
                    f"{exc.lineno}: {exc.msg}. Provide the complete syntactically valid file."
                )
            }
        old_funcs = {n.name for n in old_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        new_funcs = {n.name for n in new_tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        missing_funcs = sorted(old_funcs - new_funcs)
        if missing_funcs:
            return {
                "error": (
                    f"Patch rejected without modifying sandbox_app/{rel}: incomplete rewrite dropped existing "
                    f"function(s) {missing_funcs}. Provide the complete file preserving all imports, helpers, and functions."
                )
            }
        old_has_imports = any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in old_tree.body)
        new_has_imports = any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in new_tree.body)
        if old_has_imports and not new_has_imports:
            return {
                "error": (
                    f"Patch rejected without modifying sandbox_app/{rel}: incomplete rewrite removed module imports. "
                    "Provide the complete file including all imports."
                )
            }

    target.write_text(args.new_content, encoding="utf-8")
    inv = repo.get_or_create_investigation(ctx.issue_id, db_path=ctx.db_path)
    repo.update_investigation(inv["id"], db_path=ctx.db_path, root_cause_hypothesis=args.hypothesis, status="root_cause_found")

    patch = repo.create_patch_attempt(
        investigation_id=inv["id"],
        issue_id=ctx.issue_id,
        branch_name=args.branch_name,
        file_path=f"sandbox_app/{rel}",
        diff_content=diff_text,
        hypothesis=args.hypothesis,
        db_path=ctx.db_path,
    )
    repo.log_audit("sandbox_patch_proposed", actor_type="ai_agent", issue_id=ctx.issue_id, details={"patch_id": patch["id"], "branch": args.branch_name, "file": rel}, db_path=ctx.db_path)
    matching_test = _matching_service_test_path(f"sandbox_app/{rel}") or "sandbox_app/tests"
    return {
        "patch_id": patch["id"],
        "attempt_number": patch["attempt_number"],
        "branch_name": args.branch_name,
        "file_path": patch["file_path"],
        "diff": diff_text,
        "next_step": f"Run run_sandbox_pytest(test_path='{matching_test}') to verify this patch before creating any PR.",
    }


def _matching_service_test_path(file_path: str | None) -> str | None:
    """Return matching sandbox_app/tests/test_<service>.py for a sandbox service patch, if it exists."""
    if not file_path:
        return None
    norm = file_path.strip().replace("\\", "/")
    if norm.startswith("sandbox_app/"):
        norm = norm[len("sandbox_app/"):]
    if norm.startswith("services/") and norm.endswith(".py"):
        stem = Path(norm).stem
        candidate = f"tests/test_{stem}.py"
        if (SANDBOX_ROOT / candidate).exists():
            return f"sandbox_app/{candidate}"
    return None


def _tool_run_sandbox_pytest(ctx: ToolContext, args: RunSandboxPytestArgs) -> dict[str, Any]:
    raw_test = args.test_path.strip().replace("\\", "/").rstrip("/")
    if raw_test.startswith("sandbox_app/"):
        raw_test = raw_test[len("sandbox_app/"):]
    if raw_test in ("", "tests"):
        patches = repo.list_patch_attempts(issue_id=ctx.issue_id, db_path=ctx.db_path)
        if patches:
            scoped = _matching_service_test_path(patches[0].get("file_path"))
            if scoped:
                raw_test = scoped[len("sandbox_app/"):]
    resolved = resolve_sandbox_path(raw_test, allow_write=False, issue_id=ctx.issue_id, db_path=ctx.db_path)
    rel_from_root = resolved.relative_to(PROJECT_ROOT).as_posix()

    timeout = get_settings().pytest_timeout_seconds
    cmd = [sys.executable, "-m", "pytest", rel_from_root, "-v", "--tb=short"]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)

    proc = subprocess.run(
        cmd,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    combined_out = (proc.stdout + "\n" + proc.stderr).strip()
    if len(combined_out) > 16000:
        combined_out = combined_out[-16000:]
    passed = proc.returncode == 0

    patches = repo.list_patch_attempts(issue_id=ctx.issue_id, db_path=ctx.db_path)
    if patches:
        latest = patches[0]
        repo.update_patch_attempt(
            latest["id"],
            db_path=ctx.db_path,
            test_command=" ".join(cmd),
            test_passed=1 if passed else 0,
            test_output=combined_out,
        )
        inv = repo.get_or_create_investigation(ctx.issue_id, db_path=ctx.db_path)
        if passed:
            repo.update_investigation(inv["id"], db_path=ctx.db_path, status="fix_validated")

    repo.log_audit(
        "sandbox_pytest_executed",
        actor_type="ai_agent",
        issue_id=ctx.issue_id,
        details={"test_path": rel_from_root, "exit_code": proc.returncode, "passed": passed},
        db_path=ctx.db_path,
    )
    tested_branch = patches[0].get("branch_name") if patches else None
    return {
        "passed": passed,
        "exit_code": proc.returncode,
        "test_path": rel_from_root,
        "branch_name": tested_branch,
        "output": combined_out,
    }


def _tool_revert_patch(ctx: ToolContext, args: RevertPatchArgs) -> dict[str, Any]:
    target = resolve_sandbox_path(args.file_path, allow_write=True, issue_id=ctx.issue_id, db_path=ctx.db_path)
    rel = target.relative_to(SANDBOX_ROOT).as_posix()
    backup = BASELINE_DIR / rel
    if not backup.exists():
        return {"error": f"Baseline backup missing for {rel}"}
    shutil.copy2(backup, target)

    latest = repo.get_latest_patch_for_branch(ctx.issue_id, args.branch_name, db_path=ctx.db_path)
    if latest:
        repo.update_patch_attempt(latest["id"], db_path=ctx.db_path, pr_status="reverted")
    repo.log_audit("sandbox_patch_reverted", actor_type="ai_agent", issue_id=ctx.issue_id, details={"branch": args.branch_name, "file": rel}, db_path=ctx.db_path)
    return {"reverted": True, "file": f"sandbox_app/{rel}", "branch_name": args.branch_name}


def _tool_create_mock_pr(ctx: ToolContext, args: CreateMockPRArgs) -> dict[str, Any]:
    latest = (
        repo.get_latest_patch_for_branch(ctx.issue_id, args.branch_name, db_path=ctx.db_path)
        if args.branch_name.strip()
        else None
    )
    if not latest:
        all_patches = repo.list_patch_attempts(issue_id=ctx.issue_id, db_path=ctx.db_path)
        latest = next((p for p in all_patches if p.get("pr_status") != "reverted"), None) or (all_patches[0] if all_patches else None)
    if not latest:
        raise GuardrailViolationError(f"No patch attempt found on issue '{ctx.issue_id}'.")
    if latest.get("test_passed") != 1:
        repo.log_audit(
            "guardrail_pr_blocked_failed_tests",
            actor_type="ai_agent",
            issue_id=ctx.issue_id,
            details={"branch_name": latest.get("branch_name") or args.branch_name, "patch_id": latest["id"]},
            db_path=ctx.db_path,
        )
        raise GuardrailViolationError(
            "PR creation BLOCKED by guardrail: latest patch on this branch has NOT passed run_sandbox_pytest. "
            "Fix or revert and escalate instead."
        )

    pr_num = f"PR-{uuid.uuid4().hex[:4].upper()}"
    summary_text = args.summary.strip() or latest.get("hypothesis") or args.title
    repo.update_patch_attempt(
        latest["id"],
        db_path=ctx.db_path,
        pr_number=pr_num,
        pr_title=args.title,
        pr_status="pending_review",
    )
    approval = repo.create_approval(
        issue_id=ctx.issue_id,
        approval_type="merge_pr",
        target_id=latest["id"],
        required_role="engineer",
        summary=f"[{pr_num}] {args.title} — {summary_text}",
        db_path=ctx.db_path,
    )
    repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="awaiting_approval")
    repo.log_audit("mock_pr_created", actor_type="ai_agent", issue_id=ctx.issue_id, details={"pr_number": pr_num, "approval_id": approval["id"]}, db_path=ctx.db_path)
    return {
        "pr_number": pr_num,
        "pr_status": "pending_review",
        "approval_id": approval["id"],
        "required_role": "engineer",
        "note": "Mock PR created for Engineer review. Production auto-deploy is disabled.",
    }


def _tool_generate_or_update_prd(ctx: ToolContext, args: GenerateOrUpdatePRDArgs) -> dict[str, Any]:
    issue = repo.get_issue(ctx.issue_id, db_path=ctx.db_path)
    existing_prd = repo.get_prd_for_issue(ctx.issue_id, db_path=ctx.db_path)
    validate_issue_topic_coherence(
        issue,
        existing_prd,
        f"{args.title} {args.problem_statement} {args.proposed_solution}",
        target_kind="PRD",
        issue_id=ctx.issue_id,
        db_path=ctx.db_path,
    )
    sections = {
        "problem_statement": args.problem_statement,
        "affected_users": args.affected_users,
        "proposed_solution": args.proposed_solution,
        "alternatives_considered": args.alternatives_considered,
        "edge_cases": args.edge_cases,
        "dependencies": args.dependencies,
        "unanswered_questions": args.unanswered_questions,
    }
    if existing_prd and existing_prd["versions"]:
        latest_ver = existing_prd["versions"][0]
        has_conflict, existing_clause, new_clause = detect_prd_contradiction(
            latest_ver.get("agreed_decisions", []),
            sections,
            args.acceptance_criteria,
        )
        if has_conflict:
            conflict = repo.create_prd_conflict(
                prd_id=existing_prd["id"],
                issue_id=ctx.issue_id,
                section_key="edge_cases / data_security",
                existing_decision=existing_clause,
                conflicting_requirement=new_clause,
                ai_analysis="Automated conflict guard blocked silent overwrite of agreed PRD baseline.",
                db_path=ctx.db_path,
            )
            approval = repo.create_approval(
                issue_id=ctx.issue_id,
                approval_type="resolve_conflict",
                target_id=conflict["id"],
                required_role="pm",
                summary=f"Resolve PRD conflict: '{existing_clause}' vs '{new_clause}'",
                db_path=ctx.db_path,
            )
            repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="awaiting_approval")
            return {
                "blocked_by_conflict": True,
                "conflict_id": conflict["id"],
                "approval_id": approval["id"],
                "message": "Silent overwrite blocked! Recorded prd_conflict and created PM conflict resolution approval.",
            }

    prd = repo.upsert_prd_version(
        issue_id=ctx.issue_id,
        title=args.title,
        sections=sections,
        acceptance_criteria=args.acceptance_criteria,
        success_metrics=args.success_metrics,
        agreed_decisions=args.agreed_decisions,
        change_summary=args.change_summary,
        authored_by="ai_agent",
        status="pending_approval",
        db_path=ctx.db_path,
    )
    latest_ver_id = prd["versions"][0]["id"]
    approval = repo.create_approval(
        issue_id=ctx.issue_id,
        approval_type="signoff_prd",
        target_id=latest_ver_id,
        required_role="pm",
        summary=f"Sign off PRD v{prd['current_version']}: {args.title}",
        db_path=ctx.db_path,
    )
    repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="awaiting_approval")
    return {
        "prd_id": prd["id"],
        "version": prd["current_version"],
        "approval_id": approval["id"],
        "status": prd["status"],
    }


def _tool_flag_prd_conflict(ctx: ToolContext, args: FlagPRDConflictArgs) -> dict[str, Any]:
    issue = repo.get_issue(ctx.issue_id, db_path=ctx.db_path)
    prd = repo.get_prd_for_issue(ctx.issue_id, db_path=ctx.db_path)
    validate_issue_topic_coherence(
        issue,
        prd,
        f"{args.section_key} {args.existing_decision} {args.conflicting_requirement}",
        primary_body=args.conflicting_requirement,
        target_kind="PRD conflict",
        issue_id=ctx.issue_id,
        db_path=ctx.db_path,
    )
    if not prd:
        # Bootstrap a conflict-blocked v1 baseline PRD anchored to this issue if none existed yet.
        prd = repo.upsert_prd_version(
            issue_id=ctx.issue_id,
            title=(issue or {}).get("title") or "Pending Feature PRD",
            sections={
                "problem_statement": (issue or {}).get("initial_prompt") or args.existing_decision,
                "affected_users": f"{args.existing_stakeholder}, {args.conflicting_stakeholder}",
                "proposed_solution": f"Pending conflict resolution between {args.existing_stakeholder} and {args.conflicting_stakeholder}.",
                "alternatives_considered": f"{args.existing_decision} vs {args.conflicting_requirement}",
                "edge_cases": args.conflicting_requirement,
            },
            acceptance_criteria=[f"Resolve stakeholder conflict in {args.section_key} prior to implementation."],
            success_metrics=[],
            agreed_decisions=[{"decision": args.existing_decision, "stakeholder": args.existing_stakeholder}],
            change_summary="Baseline created to anchor stakeholder conflict record.",
            authored_by="ai_agent",
            status="conflict_blocked",
            db_path=ctx.db_path,
        )
    existing_open = [c for c in repo.list_prd_conflicts(ctx.issue_id, db_path=ctx.db_path) if c.get("status") == "open"]
    for dup in existing_open:
        if (
            dup.get("section_key", "").strip().lower() == args.section_key.strip().lower()
            and dup.get("conflicting_requirement", "").strip().lower() == args.conflicting_requirement.strip().lower()
        ):
            return {"conflict_id": dup["id"], "prd_status": "conflict_blocked", "reused_existing_conflict": True}

    ai_analysis_text = (
        args.ai_analysis.strip()
        or f"Conflict between {args.existing_stakeholder} ({args.existing_decision}) and "
        f"{args.conflicting_stakeholder} ({args.conflicting_requirement}). Implementation blocked pending approval."
    )
    conflict = repo.create_prd_conflict(
        prd_id=prd["id"],
        issue_id=ctx.issue_id,
        section_key=args.section_key,
        existing_decision=args.existing_decision,
        existing_stakeholder=args.existing_stakeholder,
        conflicting_requirement=args.conflicting_requirement,
        conflicting_stakeholder=args.conflicting_stakeholder,
        ai_analysis=ai_analysis_text,
        db_path=ctx.db_path,
    )
    approval = repo.create_approval(
        issue_id=ctx.issue_id,
        approval_type="resolve_conflict",
        target_id=conflict["id"],
        required_role="pm",
        summary=f"Resolve PRD Conflict in {args.section_key}: {args.existing_stakeholder} vs {args.conflicting_stakeholder}",
        db_path=ctx.db_path,
    )
    repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="awaiting_approval")
    return {"conflict_id": conflict["id"], "approval_id": approval["id"], "prd_status": "conflict_blocked"}


def _find_open_escalation_task(issue_id: str, db_path: Path | None) -> dict[str, Any] | None:
    tasks = repo.list_engineering_tasks(issue_id, db_path=db_path)
    return next((t for t in tasks if t.get("task_type") == "bug_escalation" and t.get("status") != "done"), None)


def _tool_create_engineering_task(ctx: ToolContext, args: CreateEngineeringTaskArgs) -> dict[str, Any]:
    issue = repo.get_issue(ctx.issue_id, db_path=ctx.db_path)
    prd = repo.get_prd_for_issue(ctx.issue_id, db_path=ctx.db_path)
    validate_issue_topic_coherence(
        issue,
        prd,
        f"{args.title} {args.description}",
        primary_body=args.description,
        target_kind="engineering task",
        issue_id=ctx.issue_id,
        db_path=ctx.db_path,
    )
    if args.task_type == "bug_escalation":
        existing_esc = _find_open_escalation_task(ctx.issue_id, ctx.db_path)
        if existing_esc:
            return {
                "task_key": existing_esc["task_key"],
                "task_id": existing_esc["id"],
                "status": existing_esc["status"],
                "reused_existing_task": True,
            }
    else:
        open_conflicts = [c for c in repo.list_prd_conflicts(ctx.issue_id, db_path=ctx.db_path) if c.get("status") == "open"]
        if open_conflicts:
            raise GuardrailViolationError(
                f"Cannot create implementation task while {len(open_conflicts)} unresolved PRD conflict(s) remain open on {issue.get('issue_key') if issue else ctx.issue_id}."
            )
        if issue and issue.get("status") == "escalated":
            raise GuardrailViolationError(
                f"Cannot create implementation task on escalated issue {issue.get('issue_key')} until escalation is resolved."
            )

    invs = repo.list_investigations(ctx.issue_id, db_path=ctx.db_path)
    eng_user = repo.get_user_by_role("engineer", db_path=ctx.db_path)
    task = repo.create_engineering_task(
        issue_id=ctx.issue_id,
        title=args.title,
        description=args.description,
        task_type=args.task_type,
        priority=args.priority,
        prd_id=prd["id"] if prd else None,
        investigation_id=invs[0]["id"] if invs else None,
        blockers=args.blockers,
        assignee_id=eng_user["id"] if eng_user else None,
        db_path=ctx.db_path,
    )
    return {"task_key": task["task_key"], "task_id": task["id"], "status": task["status"]}


def _tool_request_approval(ctx: ToolContext, args: RequestApprovalArgs) -> dict[str, Any]:
    approval = repo.create_approval(
        issue_id=ctx.issue_id,
        approval_type=args.approval_type,
        target_id=args.target_id or ctx.issue_id,
        required_role=args.required_role,
        summary=args.summary,
        db_path=ctx.db_path,
    )
    repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="awaiting_approval")
    return {"approval_id": approval["id"], "required_role": args.required_role, "status": "pending"}


def _tool_escalate_issue(ctx: ToolContext, args: EscalateIssueArgs) -> dict[str, Any]:
    issue = repo.get_issue(ctx.issue_id, db_path=ctx.db_path)
    prd = repo.get_prd_for_issue(ctx.issue_id, db_path=ctx.db_path)
    validate_issue_topic_coherence(
        issue,
        prd,
        f"{args.reason} {args.investigation_summary}",
        target_kind="escalation",
        issue_id=ctx.issue_id,
        db_path=ctx.db_path,
    )
    existing_esc = _find_open_escalation_task(ctx.issue_id, ctx.db_path)
    if existing_esc:
        repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="escalated")
        return {
            "escalated": True,
            "task_key": existing_esc["task_key"],
            "task_id": existing_esc["id"],
            "owner_role": args.recommended_owner_role,
            "reused_existing_task": True,
        }

    invs = repo.list_investigations(ctx.issue_id, db_path=ctx.db_path)
    inv_id = invs[0]["id"] if invs else None
    if inv_id:
        repo.update_investigation(inv_id, db_path=ctx.db_path, status="failed_escalated", root_cause_hypothesis=args.reason)

    owner = repo.get_user_by_role(args.recommended_owner_role, db_path=ctx.db_path)
    task = repo.create_engineering_task(
        issue_id=ctx.issue_id,
        title=f"[ESCALATED] {args.reason[:80]}",
        description=f"Investigation Summary:\n{args.investigation_summary}\n\nFailed Attempts:\n{args.failed_attempts}",
        task_type="bug_escalation",
        priority="high",
        investigation_id=inv_id,
        blockers=["Autonomous patch failed verification; requires engineering review"],
        assignee_id=owner["id"] if owner else None,
        db_path=ctx.db_path,
    )
    repo.create_followup(
        issue_id=ctx.issue_id,
        task_id=task["id"],
        followup_type="requester_update",
        message=f"Issue escalated to {args.recommended_owner_role} ({task['task_key']}): {args.reason}",
        db_path=ctx.db_path,
    )
    repo.update_issue_fields(ctx.issue_id, db_path=ctx.db_path, status="escalated", assigned_owner_id=owner["id"] if owner else None)
    repo.log_audit("issue_escalated", actor_type="ai_agent", issue_id=ctx.issue_id, details={"task_key": task["task_key"], "reason": args.reason}, db_path=ctx.db_path)
    return {"escalated": True, "task_key": task["task_key"], "task_id": task["id"], "owner_role": args.recommended_owner_role}


def _tool_record_ai_feedback(ctx: ToolContext, args: RecordAIFeedbackArgs) -> dict[str, Any]:
    issue = repo.get_issue(ctx.issue_id, db_path=ctx.db_path)
    validate_issue_anchor(issue, [args.title, args.correction_note], target_kind="AI feedback", issue_id=ctx.issue_id, db_path=ctx.db_path)
    item = repo.create_knowledge_item(
        item_type="ai_correction",
        title=args.title,
        content=args.correction_note,
        tags=args.tags or ["ai_correction"],
        source_issue_id=ctx.issue_id,
        is_active=True,
        db_path=ctx.db_path,
    )
    repo.log_audit("ai_feedback_recorded", actor_type="ai_agent", issue_id=ctx.issue_id, details={"knowledge_id": item["id"]}, db_path=ctx.db_path)
    return {"knowledge_id": item["id"], "title": item["title"]}


# ==========================================
# TOOL REGISTRY
# ==========================================

TOOL_REGISTRY: dict[str, tuple[type[BaseModel], Callable[[ToolContext, Any], dict[str, Any]], str]] = {
    "search_knowledge": (SearchKnowledgeArgs, _tool_search_knowledge, "Search active KB rules, docs, bugs & similar issues."),
    "classify_issue": (ClassifyIssueArgs, _tool_classify_issue, "Classify issue into bug, new_feature, enhancement, config_or_ops, or duplicate (never 'unclassified')."),
    "reclassify_issue": (ReclassifyIssueArgs, _tool_reclassify_issue, "Reclassify issue into bug, new_feature, enhancement, config_or_ops, or duplicate (never 'unclassified')."),
    "query_sandbox_db": (QuerySandboxDBArgs, _tool_query_sandbox_db, "Run read-only SELECT SQL on FinPulse sandbox_ops.db."),
    "read_sandbox_logs": (ReadSandboxLogsArgs, _tool_read_sandbox_logs, "Read FinPulse JSON operational logs."),
    "inspect_sandbox_config": (InspectConfigArgs, _tool_inspect_config, "Read FinPulse compliance_rules.json configuration."),
    "inspect_sandbox_api": (InspectSandboxAPIArgs, _tool_inspect_sandbox_api, "Call ONLY /catalog APIs (never pass file paths or invent routes)."),
    "search_sandbox_code": (SearchCodebaseArgs, _tool_search_codebase, "Search source files in sandbox_app/."),
    "read_sandbox_code": (ReadCodeFileArgs, _tool_read_code_file, "Read line-numbered source file in sandbox_app/."),
    "propose_sandbox_patch": (ProposePatchArgs, _tool_propose_patch, "Patch sandbox_app/services/*.py with unified diff."),
    "run_sandbox_pytest": (RunSandboxPytestArgs, _tool_run_sandbox_pytest, "Run pytest in sandbox_app/tests/."),
    "revert_sandbox_patch": (RevertPatchArgs, _tool_revert_patch, "Revert sandbox patch back to baseline."),
    "create_mock_pr": (CreateMockPRArgs, _tool_create_mock_pr, "Create mock PR + Engineer approval (requires passing pytest)."),
    "generate_or_update_prd": (GenerateOrUpdatePRDArgs, _tool_generate_or_update_prd, "Create/update versioned PRD; blocks silent conflict overwrites."),
    "flag_prd_conflict": (FlagPRDConflictArgs, _tool_flag_prd_conflict, "Flag stakeholder conflict on an agreed PRD."),
    "create_engineering_task": (CreateEngineeringTaskArgs, _tool_create_engineering_task, "Create engineering task for issue/PRD."),
    "request_approval": (RequestApprovalArgs, _tool_request_approval, "Create HITL approval gate for pm, engineer, or admin."),
    "escalate_issue": (EscalateIssueArgs, _tool_escalate_issue, "Escalate unresolved issue with diff and pytest trace."),
    "record_ai_feedback": (RecordAIFeedbackArgs, _tool_record_ai_feedback, "Save human feedback rule into KB."),
}


def _strip_schema_titles(obj: Any) -> Any:
    """Recursively remove Pydantic 'title' metadata to keep tool schemas compact for local models."""
    if isinstance(obj, dict):
        return {k: _strip_schema_titles(v) for k, v in obj.items() if k != "title"}
    if isinstance(obj, list):
        return [_strip_schema_titles(v) for v in obj]
    return obj


def get_openai_tool_schemas() -> list[dict[str, Any]]:
    """Build OpenAI Chat Completions tool definitions from Pydantic schemas."""
    schemas: list[dict[str, Any]] = []
    for name, (model_cls, _, description) in TOOL_REGISTRY.items():
        json_schema = _strip_schema_titles(model_cls.model_json_schema())
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": json_schema,
                },
            }
        )
    return schemas


def execute_tool(name: str, arguments_raw: str | dict[str, Any], ctx: ToolContext) -> tuple[str, dict[str, Any]]:
    """Validate and execute a registered backend tool.

    Returns (status: 'success'|'error'|'blocked_by_guardrail', result_dict).
    """
    if name not in TOOL_REGISTRY:
        return "error", {"error": f"Unknown tool '{name}'."}

    model_cls, fn, _ = TOOL_REGISTRY[name]
    try:
        parsed_raw = json.loads(arguments_raw) if isinstance(arguments_raw, str) else arguments_raw
        validated = model_cls.model_validate(parsed_raw or {})
    except (json.JSONDecodeError, ValidationError) as exc:
        return "error", {"error": f"Invalid arguments for {name}: {exc}"}

    try:
        result = fn(ctx, validated)
        return "success", result
    except GuardrailViolationError as exc:
        return "blocked_by_guardrail", {"blocked": True, "reason": str(exc)}
    except Exception as exc:
        return "error", {"error": f"Tool '{name}' execution error: {exc}"}
