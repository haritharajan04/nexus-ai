"""Pytest test verifying all 22 golden evaluation cases in eval/cases.json."""

from __future__ import annotations

from eval.runner import load_eval_cases, run_evaluation_suite


def test_eval_suite_has_at_least_20_cases_and_passes_all() -> None:
    cases = load_eval_cases()
    assert len(cases) >= 20, f"Expected >= 20 eval cases, got {len(cases)}"

    run_result = run_evaluation_suite(mode="deterministic")
    failed = [r for r in run_result["results"] if not r["passed"]]
    assert run_result["passed_cases"] == run_result["total_cases"], f"Failed eval cases: {failed}"
