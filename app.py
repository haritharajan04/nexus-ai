"""Nexus AI — Autonomous AI Product & Engineering Agent (Streamlit Entrypoint)."""

from __future__ import annotations

import streamlit as st

from nexus_ai.db.seed import seed_all
from nexus_ai.logging_config import setup_logging
from nexus_ai.ui.pages.ai_assistant import render_ai_assistant
from nexus_ai.ui.pages.bug_investigation import render_bug_investigation
from nexus_ai.ui.pages.evaluation import render_evaluation
from nexus_ai.ui.pages.knowledge_base import render_knowledge_base
from nexus_ai.ui.pages.overview import render_overview
from nexus_ai.ui.pages.prd_generator import render_prd_generator
from nexus_ai.ui.pages.task_management import render_task_management
from nexus_ai.ui.sidebar import render_sidebar
from nexus_ai.ui.styles import inject_styles


def main() -> None:
    st.set_page_config(
        page_title="Nexus AI | Autonomous Product & Engineering Agent",
        page_icon="N",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    setup_logging()
    seed_all()
    inject_styles()

    page, active_user = render_sidebar()

    dispatch = {
        "Overview": render_overview,
        "AI Assistant": render_ai_assistant,
        "Bug Investigation": render_bug_investigation,
        "PRD Generator": render_prd_generator,
        "Task Management": render_task_management,
        "Knowledge Base": render_knowledge_base,
        "Evaluation": render_evaluation,
    }
    renderer = dispatch.get(page, render_overview)
    renderer(active_user)


if __name__ == "__main__":
    main()
