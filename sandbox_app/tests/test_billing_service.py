"""Pytest suite for FinPulse Ops Billing & Late-Fee Service (Bug #2 / Scenario 5)."""

from __future__ import annotations

from sandbox_app.services.billing_service import calculate_late_fee


def test_late_fee_deducts_partial_payment() -> None:
    """Bug 2 (Scenario 5): Fee applies to (principal_due - partial_paid) = 6000 * 5% = 300.0."""
    fee = calculate_late_fee(
        principal_due=10000.0,
        partial_paid=4000.0,
        days_overdue=10,
        grace_period_days=5,
        tier="STANDARD",
    )
    assert fee == 300.0, f"Expected 300.0 on remaining 6000 balance, got {fee}"


def test_grace_period_waiver() -> None:
    """Accounts within grace_period_days owe 0.0 fee."""
    fee = calculate_late_fee(
        principal_due=10000.0,
        partial_paid=2000.0,
        days_overdue=5,
        grace_period_days=5,
        tier="STANDARD",
    )
    assert fee == 0.0


def test_vip_late_fee_cap() -> None:
    """VIP accounts are capped at 250.0."""
    fee = calculate_late_fee(
        principal_due=25000.0,
        partial_paid=5000.0,
        days_overdue=15,
        grace_period_days=5,
        tier="VIP",
    )
    assert fee == 250.0


def test_enterprise_tier_discount() -> None:
    """ENTERPRISE tier receives 50% contractual SLA fee discount on unpaid principal."""
    fee = calculate_late_fee(
        principal_due=50000.0,
        partial_paid=10000.0,
        days_overdue=15,
        grace_period_days=7,
        tier="ENTERPRISE",
    )
    assert fee == 1000.0


def test_fully_paid_account_owes_zero_fee() -> None:
    """Overpaid or zero remaining balance must return 0.0, never negative."""
    fee = calculate_late_fee(
        principal_due=8000.0,
        partial_paid=9000.0,
        days_overdue=20,
        grace_period_days=5,
        tier="STANDARD",
    )
    assert fee == 0.0
