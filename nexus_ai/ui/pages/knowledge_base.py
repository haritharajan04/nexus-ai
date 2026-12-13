"""6. Knowledge Base Page — Semantic/Keyword Retrieval, Business Rules & Staleness Management."""

from __future__ import annotations

import streamlit as st

from nexus_ai.db import repositories as repo
from nexus_ai.knowledge.retriever import search_knowledge_items
from nexus_ai.llm.openai_client import OpenAIClientWrapper
from nexus_ai.ui.styles import render_page_banner


def render_knowledge_base(active_user: dict) -> None:
    render_page_banner(
        "Knowledge Base & Continuous Learning",
        "Org business rules, resolved bugs, historical PRDs, product docs, AI corrections, and outdated document governance",
    )

    api_key = st.session_state.get("api_key_override") or None

    c1, c2, c3 = st.columns([2.5, 1, 1])
    query = c1.text_input("Search Knowledge Base (Hybrid Semantic + Keyword)", placeholder="e.g., 7pm calling rule, pii masking, late fee...")
    type_filter = c2.selectbox("Item Type", ["all", "business_rule", "ai_correction", "resolved_bug", "product_doc", "historical_prd"])
    include_inactive = c3.checkbox("Include Outdated Docs", value=True)

    if query.strip():
        types_arg = None if type_filter == "all" else [type_filter]
        items = search_knowledge_items(
            query=query.strip(),
            item_types=types_arg,
            top_k=15,
            include_inactive=include_inactive,
            api_key=api_key,
        )
        st.caption(f"Retrieved {len(items)} ranked matches (active business rules & AI corrections prioritized).")
    else:
        items = repo.list_knowledge_items(include_inactive=include_inactive, item_type=type_filter)

    with st.expander("Add Business Rule, Doc, or AI Correction"):
        if active_user["role"] == "requester":
            st.warning("Requester role has read-only access to Knowledge Base governance. Switch to PM, Engineer, or Admin to edit.")
        else:
            k_type = st.selectbox("Category", ["business_rule", "ai_correction", "product_doc", "resolved_bug", "historical_prd"])
            k_title = st.text_input("Title")
            k_content = st.text_area("Rule / Documentation Content", height=90)
            k_tags = st.text_input("Tags (comma-separated)", placeholder="compliance, dialer, export")
            if st.button("Save to Knowledge Base", type="primary") and k_title.strip() and k_content.strip():
                emb = OpenAIClientWrapper(
                    api_key=api_key,
                    provider=st.session_state.get("llm_provider_override"),
                ).embed_text(f"{k_title} {k_content}")
                repo.create_knowledge_item(
                    item_type=k_type,
                    title=k_title.strip(),
                    content=k_content.strip(),
                    tags=[t.strip() for t in k_tags.split(",") if t.strip()],
                    is_active=True,
                    embedding=emb,
                    created_by=active_user["id"],
                )
                repo.log_audit("knowledge_item_created", actor_type="user", actor_id=active_user["id"], details={"title": k_title, "type": k_type})
                st.success("Knowledge item saved!")
                st.rerun()

    st.divider()
    for item in items:
        active_label = "ACTIVE" if item["is_active"] else "OUTDATED / SUPERSEDED"
        score_txt = f" | Relevance: `{item['score']}`" if "score" in item else ""
        with st.container(border=True):
            col_left, col_right = st.columns([4, 1])
            with col_left:
                st.markdown(f"**{item['title']}** `{item['item_type']}` • `{active_label}`{score_txt}")
                st.write(item["content"])
                if item.get("tags"):
                    st.caption("Tags: " + ", ".join(item["tags"]))
            with col_right:
                if active_user["role"] != "requester":
                    if item["is_active"]:
                        other_active = [k for k in repo.list_knowledge_items(include_inactive=False) if k["id"] != item["id"]]
                        sup_opts = {"None (mark outdated only)": None}
                        sup_opts.update({k["title"][:45]: k["id"] for k in other_active})
                        sup_choice = st.selectbox("Superseded by", list(sup_opts.keys()), key=f"sup_{item['id']}")
                        if st.button("Mark Outdated", key=f"deact_{item['id']}", width="stretch"):
                            repo.set_knowledge_active(item["id"], False, superseded_by=sup_opts[sup_choice])
                            st.rerun()
                    else:
                        if st.button("Reactivate", key=f"react_{item['id']}", width="stretch"):
                            repo.set_knowledge_active(item["id"], True)
                            st.rerun()
