"""Sidebar navigation, RBAC persona switcher, OpenAI key status, and sandbox controls."""

from __future__ import annotations

import streamlit as st

from nexus_ai.config import get_settings, has_explicit_llm_provider
from nexus_ai.db import repositories as repo
from nexus_ai.llm.openai_client import check_ollama_health
from sandbox_app.seed_sandbox import reset_sandbox

PAGES = [
    "Overview",
    "AI Assistant",
    "Bug Investigation",
    "PRD Generator",
    "Task Management",
    "Knowledge Base",
    "Evaluation",
]


def render_sidebar() -> tuple[str, dict]:
    """Render sidebar controls and return (active_page, current_user_dict)."""
    users = repo.list_users()
    if "current_page" not in st.session_state:
        st.session_state["current_page"] = "Overview"
    if "nav_radio" not in st.session_state:
        st.session_state["nav_radio"] = st.session_state["current_page"]
    elif st.session_state.get("current_page") != st.session_state.get("_last_nav_radio"):
        if st.session_state["current_page"] in PAGES:
            st.session_state["nav_radio"] = st.session_state["current_page"]
    if "active_user_id" not in st.session_state and users:
        st.session_state["active_user_id"] = users[0]["id"]
    if "api_key_override" not in st.session_state:
        st.session_state["api_key_override"] = ""

    with st.sidebar:
        st.markdown("## Nexus AI")
        st.caption("Autonomous Product & Engineering Agent")

        page = st.radio(
            "Navigation",
            PAGES,
            key="nav_radio",
        )
        st.session_state["current_page"] = page
        st.session_state["_last_nav_radio"] = page

        st.divider()
        st.markdown("### Active RBAC Persona")
        user_map = {f"{u['full_name']} ({u['role'].upper()})": u for u in users}
        labels = list(user_map.keys())
        default_idx = 0
        for idx, u in enumerate(users):
            if u["id"] == st.session_state.get("active_user_id"):
                default_idx = idx
                break
        selected_label = st.selectbox("Switch Stakeholder / Role", labels, index=default_idx)
        active_user = user_map[selected_label]
        st.session_state["active_user_id"] = active_user["id"]
        st.caption(f"Dept: {active_user['department']} | Role: `{active_user['role']}`")

        st.divider()
        st.markdown("### AI Provider Configuration")
        settings = get_settings()
        provider_options = ["ollama", "openai"]
        default_provider = st.session_state.get("llm_provider_override")
        if not default_provider:
            default_provider = settings.effective_provider()
            # On cloud deployments where no explicit LLM_PROVIDER is set and local Ollama is unreachable,
            # automatically select OpenAI if an API key is provided via Streamlit Secrets or env vars.
            if not has_explicit_llm_provider() and settings.has_valid_api_key():
                ollama_up, _, _ = check_ollama_health(settings.ollama_base_url, timeout=0.4)
                if not ollama_up:
                    default_provider = "openai"
        chosen_provider = st.selectbox(
            "Provider",
            provider_options,
            index=provider_options.index(default_provider) if default_provider in provider_options else 0,
            key="provider_select",
        )
        st.session_state["llm_provider_override"] = chosen_provider

        if chosen_provider == "ollama":
            ok, models, status_msg = check_ollama_health(settings.ollama_base_url)
            if ok:
                st.success(f"Ollama Ready ({settings.ollama_model})")
                st.caption(f"URL: `{settings.ollama_base_url}` | {status_msg}")
            else:
                st.warning(
                    f"Ollama unreachable at `{settings.ollama_base_url}`. "
                    "Start local Ollama (`ollama serve`), or switch Provider to `openai` with `OPENAI_API_KEY` in Streamlit Secrets / `.env`."
                )
        else:
            entered_key = st.text_input(
                "OpenAI API Key (optional override)",
                value=st.session_state.get("api_key_override", ""),
                type="password",
                help="Reads OPENAI_API_KEY from Streamlit Secrets or .env/environment by default. Enter here to override for this session.",
            )
            st.session_state["api_key_override"] = entered_key.strip()
            effective = st.session_state["api_key_override"] or None
            if settings.has_valid_api_key(effective):
                st.success(f"OpenAI Ready ({settings.primary_model})")
            else:
                st.warning("No valid OPENAI_API_KEY detected. Add it to Streamlit Secrets, `.env`, or above.")

        st.divider()
        if st.button("Reset FinPulse Sandbox", width="stretch"):
            res = reset_sandbox(restore_code=True)
            st.success("Sandbox reset to clean baseline!")
            st.caption(f"Restored: {res['restored_files']}")

    return page, active_user
