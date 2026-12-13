"""Report Export & WhatsApp Notification Service for FinPulse Ops.

Contains reproducible Bug #3:
`export_collections_csv` fails to mask phone numbers and leaks personal email
even when `mask_pii=True`, violating compliance policy.
"""

from __future__ import annotations

import csv
import io
from typing import Any


def mask_phone_number(phone: str) -> str:
    """Mask all but the last 4 digits of a phone number."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) <= 4:
        return "****"
    return "*" * (len(digits) - 4) + digits[-4:]


def export_collections_csv(rows: list[dict[str, Any]], mask_pii: bool = True) -> str:
    """Export collection records to CSV format.

    BUG: Ignores `mask_pii` flag and exports raw phone numbers & personal emails.
    """
    output = io.StringIO()
    # BUG: personal_email should be excluded when mask_pii=True, and phone should be masked
    fieldnames = ["account_id", "customer_name", "phone", "personal_email", "zone", "amount", "status"]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                "account_id": row.get("account_id", ""),
                "customer_name": row.get("customer_name", ""),
                "phone": row.get("phone", ""),  # BUG: does not call mask_phone_number when mask_pii=True
                "personal_email": row.get("personal_email", ""),
                "zone": row.get("zone", ""),
                "amount": row.get("amount", 0.0),
                "status": row.get("status", ""),
            }
        )
    return output.getvalue()


def classify_whatsapp_retry(error_code: str, attempt_count: int) -> str:
    """Determine next state for a failed WhatsApp collection reminder."""
    permanent_errors = {"INVALID_NUMBER", "OPTED_OUT", "BLOCKED_USER"}
    if error_code in permanent_errors:
        return "PERMANENT_FAILURE"
    if attempt_count >= 3:
        return "DEAD_LETTER"
    return "RETRY_SCHEDULED"
