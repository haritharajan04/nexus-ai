"""Hybrid semantic + keyword knowledge retrieval with staleness & rule-priority filtering."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from nexus_ai.db.repositories import list_issues, list_knowledge_items
from nexus_ai.llm.openai_client import OpenAIClientWrapper, cosine_similarity


TYPE_WEIGHTS = {
    "business_rule": 1.35,
    "ai_correction": 1.30,
    "resolved_bug": 1.15,
    "historical_prd": 1.05,
    "product_doc": 1.00,
}


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]{2,}", text.lower()))


def search_knowledge_items(
    query: str,
    item_types: list[str] | None = None,
    top_k: int = 5,
    include_inactive: bool = False,
    api_key: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Retrieve top-k relevant knowledge items using embeddings (if available) + keyword/tag scoring."""
    items = list_knowledge_items(include_inactive=include_inactive, db_path=db_path)
    if item_types:
        allowed = set(item_types)
        items = [it for it in items if it["item_type"] in allowed]

    if not items:
        return []

    query_tokens = _tokenize(query)
    query_vec: list[float] | None = None
    if api_key is not None or any(it.get("embedding") for it in items):
        client = OpenAIClientWrapper(api_key=api_key)
        query_vec = client.embed_text(query)

    scored: list[tuple[float, dict[str, Any]]] = []
    for item in items:
        haystack = f"{item['title']} {item['content']} {' '.join(item.get('tags', []))}"
        item_tokens = _tokenize(haystack)
        overlap = len(query_tokens & item_tokens)
        keyword_score = overlap / max(1, len(query_tokens))

        # Exact tag bonus
        tag_tokens = _tokenize(" ".join(item.get("tags", [])))
        tag_bonus = 0.25 * len(query_tokens & tag_tokens)

        semantic_score = 0.0
        if query_vec and item.get("embedding"):
            semantic_score = max(0.0, cosine_similarity(query_vec, item["embedding"]))

        base_score = (0.55 * semantic_score + 0.45 * keyword_score + tag_bonus) if semantic_score > 0 else (keyword_score + tag_bonus)
        weighted_score = base_score * TYPE_WEIGHTS.get(item["item_type"], 1.0)

        if weighted_score > 0 or not query.strip():
            enriched = {
                "id": item["id"],
                "item_type": item["item_type"],
                "title": item["title"],
                "content": item["content"],
                "tags": item["tags"],
                "source_issue_id": item.get("source_issue_id"),
                "is_active": item["is_active"],
                "updated_at": item["updated_at"],
                "score": round(weighted_score, 4),
            }
            scored.append((weighted_score, enriched))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [entry for _, entry in scored[:top_k]]


def find_similar_issues(
    query: str,
    exclude_issue_id: str | None = None,
    top_k: int = 3,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Find existing issues in SQLite with token overlap for duplicate detection."""
    query_tokens = _tokenize(query)
    if not query_tokens:
        return []
    issues = list_issues(db_path=db_path)
    scored: list[tuple[float, dict[str, Any]]] = []
    for iss in issues:
        if exclude_issue_id and iss["id"] == exclude_issue_id:
            continue
        text = f"{iss['title']} {iss['initial_prompt']}"
        tokens = _tokenize(text)
        overlap = len(query_tokens & tokens)
        if overlap == 0:
            continue
        jaccard = overlap / max(1, len(query_tokens | tokens))
        recall = overlap / max(1, len(query_tokens))
        score = round(0.5 * jaccard + 0.5 * recall, 4)
        if score >= 0.15:
            scored.append(
                (
                    score,
                    {
                        "issue_key": iss["issue_key"],
                        "title": iss["title"],
                        "initial_prompt": iss["initial_prompt"][:240],
                        "current_classification": iss["current_classification"],
                        "status": iss["status"],
                        "similarity_score": score,
                    },
                )
            )
    scored.sort(key=lambda p: p[0], reverse=True)
    return [item for _, item in scored[:top_k]]
