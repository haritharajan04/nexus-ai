"""Enterprise styling helpers and status badges for Nexus AI Streamlit UI."""

from __future__ import annotations

import streamlit as st


CUSTOM_CSS = """
<style>
    .block-container {
        padding-top: 1.4rem;
        padding-bottom: 2.5rem;
        max-width: 1400px;
    }
    .nexus-header {
        background: linear-gradient(135deg, #0f172a 0%, #1e293b 65%, #312e81 100%);
        color: #f8fafc;
        padding: 1.15rem 1.5rem;
        border-radius: 12px;
        margin-bottom: 1.2rem;
        border: 1px solid rgba(148, 163, 184, 0.2);
    }
    .nexus-header h1 {
        margin: 0;
        font-size: 1.55rem;
        font-weight: 700;
        letter-spacing: -0.02em;
    }
    .nexus-header p {
        margin: 0.3rem 0 0 0;
        color: #cbd5e1;
        font-size: 0.92rem;
    }
    .nexus-card {
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 10px;
        padding: 1rem 1.1rem;
        margin-bottom: 0.75rem;
        box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }
    .badge {
        display: inline-block;
        padding: 0.18rem 0.55rem;
        border-radius: 9999px;
        font-size: 0.74rem;
        font-weight: 600;
        margin-right: 0.35rem;
    }
    .badge-bug { background: #fee2e2; color: #991b1b; }
    .badge-new_feature { background: #dbeafe; color: #1e40af; }
    .badge-enhancement { background: #e0e7ff; color: #3730a3; }
    .badge-config_or_ops { background: #fef3c7; color: #92400e; }
    .badge-duplicate { background: #f1f5f9; color: #475569; }
    .badge-unclassified { background: #f3f4f6; color: #6b7280; }
</style>
"""


def inject_styles() -> None:
    """Inject enterprise CSS into the current Streamlit page."""
    st.markdown(CUSTOM_CSS, unsafe_allow_html=True)


def render_page_banner(title: str, subtitle: str) -> None:
    """Render a consistent enterprise page banner."""
    st.markdown(
        f"""
        <div class="nexus-header">
            <h1>{title}</h1>
            <p>{subtitle}</p>
        </div>
        """,
        unsafe_allow_html=True,
    )


def classification_badge(classification: str) -> str:
    """Return HTML pill badge for a classification value."""
    safe = classification or "unclassified"
    return f'<span class="badge badge-{safe}">{safe.upper()}</span>'
