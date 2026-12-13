"""Strict code-enforced security & workflow guardrails for Nexus AI."""

from __future__ import annotations

import re
from pathlib import Path

from nexus_ai.config import SANDBOX_ROOT
from nexus_ai.db.repositories import log_audit


class GuardrailViolationError(PermissionError):
    """Raised whenever an agent tool call violates a security or workflow guardrail."""


FORBIDDEN_SQL_KEYWORDS = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "REPLACE",
    "ATTACH",
    "DETACH",
    "PRAGMA",
    "VACUUM",
    "REINDEX",
)


def validate_readonly_sql(sql_query: str, issue_id: str | None = None, db_path: Path | None = None) -> str:
    """Ensure SQL query is a single read-only SELECT statement."""
    cleaned = sql_query.strip()
    if not cleaned:
        raise GuardrailViolationError("Empty SQL query is not allowed.")

    # Disallow SQL comments and multi-statements
    if "--" in cleaned or "/*" in cleaned or "*/" in cleaned:
        log_audit("guardrail_sql_blocked", actor_type="ai_agent", issue_id=issue_id, details={"reason": "sql_comment", "query": cleaned[:200]}, db_path=db_path)
        raise GuardrailViolationError("SQL comments are blocked by read-only guardrail.")

    stripped_semi = cleaned.rstrip(";").strip()
    if ";" in stripped_semi:
        log_audit("guardrail_sql_blocked", actor_type="ai_agent", issue_id=issue_id, details={"reason": "multi_statement", "query": cleaned[:200]}, db_path=db_path)
        raise GuardrailViolationError("Multiple SQL statements are blocked by read-only guardrail.")

    upper = stripped_semi.upper()
    if not (upper.startswith("SELECT ") or upper.startswith("WITH ")):
        log_audit("guardrail_sql_blocked", actor_type="ai_agent", issue_id=issue_id, details={"reason": "non_select", "query": cleaned[:200]}, db_path=db_path)
        raise GuardrailViolationError("Only SELECT queries are permitted against the sandbox database.")

    for kw in FORBIDDEN_SQL_KEYWORDS:
        if re.search(rf"\b{kw}\b", upper):
            log_audit("guardrail_sql_blocked", actor_type="ai_agent", issue_id=issue_id, details={"reason": f"forbidden_keyword_{kw}", "query": cleaned[:200]}, db_path=db_path)
            raise GuardrailViolationError(f"Forbidden SQL keyword '{kw}' blocked by read-only guardrail.")

    return stripped_semi


def resolve_sandbox_path(
    rel_or_path: str,
    allow_write: bool = False,
    issue_id: str | None = None,
    db_path: Path | None = None,
) -> Path:
    """Canonicalize path and verify strict containment inside SANDBOX_ROOT."""
    raw = (rel_or_path or "").strip().replace("\\", "/")
    if raw.startswith("sandbox_app/"):
        raw = raw[len("sandbox_app/"):]

    candidate = (SANDBOX_ROOT / raw).resolve()
    sandbox_resolved = SANDBOX_ROOT.resolve()

    if not candidate.is_relative_to(sandbox_resolved):
        log_audit(
            "guardrail_path_traversal_blocked",
            actor_type="ai_agent",
            issue_id=issue_id,
            details={"requested_path": rel_or_path},
            db_path=db_path,
        )
        raise GuardrailViolationError(
            f"Path '{rel_or_path}' escapes SANDBOX_ROOT and was blocked."
        )

    rel = candidate.relative_to(sandbox_resolved).as_posix()
    if rel.startswith(".baseline"):
        raise GuardrailViolationError("Direct access to .baseline snapshot is forbidden.")

    if allow_write:
        if not rel.startswith("services/") or not rel.endswith(".py"):
            log_audit(
                "guardrail_write_scope_blocked",
                actor_type="ai_agent",
                issue_id=issue_id,
                details={"requested_path": rel},
                db_path=db_path,
            )
            raise GuardrailViolationError(
                f"Autonomous patching is restricted to sandbox_app/services/*.py (attempted: '{rel}'). "
                "Compliance configs and test files cannot be modified autonomously."
            )

    return candidate


def detect_prd_contradiction(
    existing_decisions: list[dict],
    new_sections: dict,
    new_acceptance_criteria: list[str],
) -> tuple[bool, str, str]:
    """Heuristic contradiction check against locked stakeholder decisions & PII rules.

    Returns (has_conflict, existing_clause, new_clause).
    """
    combined_new = (
        " ".join(str(v) for v in new_sections.values()) + " " + " ".join(new_acceptance_criteria)
    ).lower()

    for decision in existing_decisions:
        clause = str(decision.get("decision", "")).lower()
        # 1. Check PII masking vs unmasked export contradiction
        if ("mask" in clause or "exclude personal email" in clause) and (
            "unmasked" in combined_new or "without masking" in combined_new or "full customer phone" in combined_new
        ):
            return True, str(decision.get("decision")), "Proposed update requests unmasked phone/PII export."
        if ("unmasked" in clause or "without masking" in clause) and (
            "mask" in combined_new and ("phone" in combined_new or "pii" in combined_new)
        ):
            return True, str(decision.get("decision")), "Proposed update requires masking customer phone numbers / PII."

        # 2. Check calling-hours compliance contradiction (7 PM / 19:00 vs after 7 PM / 9 PM)
        if ("7 pm" in clause or "19:00" in clause or "7:00 pm" in clause) and (
            "9 pm" in combined_new or "21:00" in combined_new or "after 7 pm" in combined_new or "disable calling window" in combined_new
        ):
            return True, str(decision.get("decision")), "Proposed update relaxes or disables the 7:00 PM calling window policy."

        # 3. Check human-review / approval gate contradiction
        if ("human" in clause and ("review" in clause or "approval" in clause)) and (
            "auto-commit without review" in combined_new
            or "skip approval" in combined_new
            or "auto-deploy" in combined_new
            or "without human approval" in combined_new
            or ("automatically" in combined_new and ("send" in combined_new or "schedule" in combined_new or "execute" in combined_new))
        ):
            return True, str(decision.get("decision")), "Proposed update bypasses agreed human review / approval gate."

    return False, "", ""


_ISSUE_KEY_RE = re.compile(r"\bNX-\d+\b", re.IGNORECASE)
_SHORT_DOMAIN_TERMS = {"csv", "fee", "pii", "rbi", "sla", "vip", "sql"}
_GENERIC_WORKFLOW_WORDS = {
    "feature",
    "features",
    "issue",
    "issues",
    "request",
    "requests",
    "conflict",
    "conflicting",
    "requirement",
    "requirements",
    "stakeholder",
    "stakeholders",
    "approval",
    "approvals",
    "operations",
    "compliance",
    "policy",
    "policies",
    "pending",
    "review",
    "customer",
    "customers",
    "collection",
    "collections",
    "system",
    "agent",
    "agents",
    "team",
    "manager",
    "managers",
    "lead",
    "escalate",
    "escalated",
    "escalation",
    "create",
    "created",
    "record",
    "document",
    "human",
    "action",
    "actions",
    "manual",
    "resolve",
    "resolved",
    "decision",
    "decisions",
    "blocked",
    "separate",
    "summary",
    "investigation",
    "autonomous",
    "patch",
    "failed",
    "verification",
    "engineering",
    "task",
    "tasks",
    "please",
    "should",
    "current",
    "until",
    "before",
    "after",
    "improve",
    "productivity",
    "sandbox",
    "test",
    "tests",
    "based",
    "using",
    "with",
    "from",
    "that",
    "this",
    "have",
    "need",
    "want",
    "into",
    "only",
    "none",
    "agreed",
    "baseline",
}


def _normalize_domain_token(tok: str) -> str:
    low = tok.lower()
    if low.startswith("unmask"):
        return "mask"
    for prefix in ("priorit", "export", "mask", "remind", "schedul", "report", "phone", "email", "calculat", "refund", "revers", "rollup", "dialer", "bill", "dashb"):
        if low.startswith(prefix):
            return prefix
    if low.endswith("ing") and len(low) > 6:
        return low[:-3]
    if low.endswith("s") and len(low) > 4:
        return low[:-1]
    return low


def _domain_tokens(text: str) -> set[str]:
    raw = re.findall(r"[a-zA-Z]{3,}", _ISSUE_KEY_RE.sub(" ", text or ""))
    out: set[str] = set()
    for word in raw:
        w = word.lower()
        if (len(w) >= 4 or w in _SHORT_DOMAIN_TERMS) and w not in _GENERIC_WORKFLOW_WORDS:
            norm = _normalize_domain_token(w)
            if norm not in _GENERIC_WORKFLOW_WORDS:
                out.add(norm)
    return out


def validate_issue_anchor(
    issue: dict[str, Any] | None,
    texts: list[str],
    target_kind: str = "record",
    issue_id: str | None = None,
    db_path: Path | None = None,
) -> None:
    """Block tool payloads that reference a different issue key (NX-XXX) than the anchored issue."""
    if not issue or not issue.get("issue_key"):
        return
    current_key = str(issue["issue_key"]).upper()
    combined = " ".join(str(t) for t in texts if t)
    for found in _ISSUE_KEY_RE.findall(combined):
        found_u = found.upper()
        if found_u != current_key:
            log_audit(
                "guardrail_cross_issue_blocked",
                actor_type="ai_agent",
                issue_id=issue_id or issue.get("id"),
                details={"reason": "foreign_issue_key", "current_key": current_key, "foreign_key": found_u, "target_kind": target_kind},
                db_path=db_path,
            )
            raise GuardrailViolationError(
                f"Cross-issue attachment blocked: {target_kind} references '{found_u}', "
                f"which does not match the current anchored issue '{current_key}'."
            )


_DOMAIN_CLUSTERS: dict[str, set[str]] = {
    "csv_export_pii": {"csv", "export", "mask", "phone", "email", "pii"},
    "ai_prioritisation": {"priorit", "remind", "schedul"},
    "dashboard_rollup": {"dashb", "rollup", "refund", "revers", "settlement"},
    "dialer_compliance": {"dialer", "calling", "window", "rbi", "trai"},
    "billing_late_fee": {"late", "bill", "grace", "principal", "tier", "fee"},
}


def _matched_clusters(tokens: set[str]) -> set[str]:
    return {name for name, ctokens in _DOMAIN_CLUSTERS.items() if tokens & ctokens}


def is_topic_coherent_with_issue(
    issue: dict[str, Any] | None,
    prd: dict[str, Any] | None,
    payload_text: str,
    primary_body: str | None = None,
) -> tuple[bool, str]:
    """Check whether conflict/task/escalation text belongs to the anchored issue's domain."""
    if not issue:
        return True, ""
    lowered = (payload_text or "").lower()
    if "separate from" in lowered or "two separate requests" in lowered or "unrelated to" in lowered:
        return False, f"Payload explicitly references a separate/unrelated request rather than '{issue.get('issue_key')}'."

    anchor_text = f"{issue.get('title', '')} {issue.get('initial_prompt', '')} {(prd or {}).get('title', '')}"
    anchor_tokens = _domain_tokens(anchor_text)
    anchor_clusters = _matched_clusters(anchor_tokens)
    if not anchor_clusters:
        return True, ""

    def _strip_echo(text: str) -> str:
        out = text or ""
        if issue.get("issue_key"):
            out = re.sub(re.escape(str(issue["issue_key"])), " ", out, flags=re.IGNORECASE)
        if issue.get("title"):
            out = re.sub(re.escape(str(issue["title"])), " ", out, flags=re.IGNORECASE)
        return out

    target_tokens = _domain_tokens(_strip_echo(payload_text))
    target_clusters = _matched_clusters(target_tokens)
    if target_clusters and not (anchor_clusters & target_clusters):
        return False, (
            f"Payload domain ({', '.join(sorted(target_clusters))}) conflicts with anchored issue "
            f"'{issue.get('issue_key')}' domain ({', '.join(sorted(anchor_clusters))})."
        )

    if primary_body:
        body_tokens = _domain_tokens(_strip_echo(primary_body))
        body_clusters = _matched_clusters(body_tokens)
        if body_clusters and not (anchor_clusters & body_clusters):
            return False, (
                f"Substantive details ({', '.join(sorted(body_clusters))}) belong to a different domain than "
                f"anchored issue '{issue.get('issue_key')}' ({', '.join(sorted(anchor_clusters))})."
            )

    return True, ""


def validate_issue_topic_coherence(
    issue: dict[str, Any] | None,
    prd: dict[str, Any] | None,
    payload_text: str,
    primary_body: str | None = None,
    target_kind: str = "record",
    issue_id: str | None = None,
    db_path: Path | None = None,
) -> None:
    """Enforce both issue-key anchoring and topic coherence before persisting conflicts or tasks."""
    validate_issue_anchor(issue, [payload_text, primary_body or ""], target_kind=target_kind, issue_id=issue_id, db_path=db_path)
    ok, reason = is_topic_coherent_with_issue(issue, prd, payload_text, primary_body=primary_body)
    if not ok:
        log_audit(
            "guardrail_cross_issue_blocked",
            actor_type="ai_agent",
            issue_id=issue_id or (issue or {}).get("id"),
            details={"reason": "topic_mismatch", "target_kind": target_kind, "detail": reason},
            db_path=db_path,
        )
        raise GuardrailViolationError(f"Cross-issue attachment blocked ({target_kind}): {reason}")


def wrap_untrusted_data(label: str, content: str) -> str:
    """Frame untrusted external text as passive data to mitigate prompt injection."""
    return f"<UNTRUSTED_DATA source=\"{label}\">\n{content}\n</UNTRUSTED_DATA>"
