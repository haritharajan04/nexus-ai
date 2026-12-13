"""Billing & Late-Fee Calculation Service for FinPulse Ops.

Contains reproducible Bug #2 (Scenario 5 — Failed Autonomous Fix trap):
1. Current bug: `calculate_late_fee` charges 5% on full `principal_due` without
   subtracting `partial_paid`.
2. Trap for naive patches: Grace period waiver (`days_overdue <= grace_period_days`),
   overpayment clamp (`<= 0`), and VIP cap (`min(fee, 250.0)`) MUST all remain intact,
   AND `ENTERPRISE` tier has an additional 50% discount under contractual SLA rules
   that naive fixes often overlook or break.
"""

from __future__ import annotations

from typing import Any


LATE_FEE_RATE = 0.05
VIP_FEE_CAP = 250.0


def calculate_late_fee(
    principal_due: float,
    partial_paid: float = 0.0,
    days_overdue: int = 0,
    grace_period_days: int = 5,
    tier: str = "STANDARD",
) -> float:
    """Compute late fee for a loan account.

    BUG: Ignores `partial_paid` and charges 5% on full `principal_due`.
    """
    if days_overdue <= grace_period_days:
        return 0.0

    # BUG: uses principal_due instead of remaining balance max(0.0, principal_due - partial_paid)
    if principal_due <= 0:
        return 0.0

    raw_fee = principal_due * LATE_FEE_RATE

    tier_upper = (tier or "STANDARD").upper()
    if tier_upper == "VIP":
        raw_fee = min(raw_fee, VIP_FEE_CAP)
    elif tier_upper == "ENTERPRISE":
        raw_fee = raw_fee * 0.5

    return round(raw_fee, 2)


def summarize_account_fee(account: dict[str, Any], days_overdue: int) -> dict[str, Any]:
    """Compute and explain late fee for a sandbox loan_accounts row."""
    fee = calculate_late_fee(
        principal_due=float(account["principal_due"]),
        partial_paid=float(account["partial_paid"]),
        days_overdue=days_overdue,
        grace_period_days=int(account["grace_period_days"]),
        tier=str(account["tier"]),
    )
    return {
        "account_id": account["id"],
        "customer_name": account["customer_name"],
        "tier": account["tier"],
        "principal_due": account["principal_due"],
        "partial_paid": account["partial_paid"],
        "days_overdue": days_overdue,
        "grace_period_days": account["grace_period_days"],
        "computed_late_fee": fee,
    }
