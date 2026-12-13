"""7. Evaluation Page — 22-Case AI & Backend Evaluation Harness + Cost/Latency Metrics."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from eval.runner import load_eval_cases, run_evaluation_suite
from nexus_ai.config import get_settings
from nexus_ai.db import repositories as repo
from nexus_ai.llm.openai_client import LLMConnectionError, OpenAIConfigError
from nexus_ai.ui.styles import render_page_banner


def render_evaluation(active_user: dict) -> None:
    render_page_banner(
        "AI Evaluation, Guardrails & Cost Telemetry",
        "22 golden test cases covering all 5 mandatory scenarios, 5-way classification, staleness filtering, and security guardrails",
    )

    cases = load_eval_cases()
    api_key = st.session_state.get("api_key_override") or None
    provider_override = st.session_state.get("llm_provider_override") or None
    settings = get_settings()
    active_provider = settings.effective_provider(provider_override)
    active_model = settings.active_model(active_provider)

    c1, c2, c3 = st.columns([1.5, 1.5, 1])
    with c1:
        if st.button(f"Run Deterministic Suite ({len(cases)} Cases)", type="primary", width="stretch"):
            with st.spinner("Running 22 real backend, sandbox, guardrail & workflow evaluations..."):
                run_res = run_evaluation_suite(mode="deterministic")
            st.success(f"Completed: {run_res['passed_cases']}/{run_res['total_cases']} passed!")
            st.rerun()

    with c2:
        live_n = st.number_input("Live AI Cases", min_value=1, max_value=len(cases), value=5)
        if st.button(f"Run Live AI ({active_provider}) + Judge Eval", width="stretch"):
            if not settings.is_llm_configured(api_key, provider_override=provider_override):
                st.error("Configured AI provider is not ready. Check sidebar provider settings or .env.")
            else:
                try:
                    with st.spinner(f"Running {live_n} live {active_provider} ({active_model}) agent turns + LLM-as-judge..."):
                        run_res = run_evaluation_suite(
                            mode="llm_live",
                            max_live_cases=int(live_n),
                            api_key=api_key,
                            provider_override=provider_override,
                        )
                    st.success(f"Live Eval Completed: {run_res['passed_cases']}/{run_res['total_cases']} passed (${run_res['total_cost_usd']:.4f})")
                    st.rerun()
                except (OpenAIConfigError, LLMConnectionError) as exc:
                    st.error(str(exc))
                except Exception as exc:
                    st.error(f"Evaluation failed: {exc}")

    with c3:
        st.metric("Golden Test Cases", len(cases))

    st.divider()
    runs = repo.list_eval_runs()
    if runs:
        latest = runs[0]
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Latest Pass Rate", f"{latest['passed_cases']}/{latest['total_cases']}")
        m2.metric("Avg Judge Score", f"{latest['avg_judge_score']} / 5.0")
        m3.metric("Total Cost (USD)", f"${latest['total_cost_usd']:.5f}")
        m4.metric("Avg Latency", f"{latest['avg_latency_ms']} ms")

        st.subheader(f"Latest Run Breakdown: {latest['run_label']}")
        st.dataframe(pd.DataFrame(latest["results"]), width="stretch", hide_index=True)

        with st.expander("Historical Evaluation Runs"):
            hist_df = pd.DataFrame(
                [
                    {
                        "Timestamp": r["created_at"][:19],
                        "Label": r["run_label"],
                        "Model": r["model_name"],
                        "Passed": f"{r['passed_cases']}/{r['total_cases']}",
                        "Judge": r["avg_judge_score"],
                        "Cost (USD)": r["total_cost_usd"],
                        "Avg ms": r["avg_latency_ms"],
                    }
                    for r in runs
                ]
            )
            st.dataframe(hist_df, width="stretch", hide_index=True)
    else:
        st.info("No evaluation runs recorded yet. Click 'Run Deterministic Suite' above to execute all 22 test cases.")

    with st.expander(f"Inspect Golden Evaluation Dataset ({len(cases)} Cases)"):
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "ID": c["id"],
                        "Category": c["category"],
                        "Name": c["name"],
                        "Expected Class": c["expected_classification"],
                        "Check Type": c["check_type"],
                    }
                    for c in cases
                ]
            ),
            width="stretch",
            hide_index=True,
        )
