"""Pytest suite for FinPulse Ops Export & WhatsApp Service (Bug #3)."""

from __future__ import annotations

import csv
import io

from sandbox_app.services.export_service import classify_whatsapp_retry, export_collections_csv


def test_export_masks_phone_and_excludes_email_when_pii_masked() -> None:
    """Bug 3: CSV export with mask_pii=True must mask phone numbers and omit personal_email."""
    sample_rows = [
        {
            "account_id": "LN-1001",
            "customer_name": "Aarav Mehta",
            "phone": "+91-9820112233",
            "personal_email": "aarav.mehta@example.com",
            "zone": "West",
            "amount": 45000.0,
            "status": "PAID",
        }
    ]
    csv_text = export_collections_csv(sample_rows, mask_pii=True)
    reader = csv.DictReader(io.StringIO(csv_text))
    parsed = list(reader)
    assert len(parsed) == 1
    assert "personal_email" not in parsed[0], "personal_email must be excluded when mask_pii=True"
    assert parsed[0]["phone"].endswith("2233") and "982011" not in parsed[0]["phone"]


def test_whatsapp_permanent_failure_classification() -> None:
    """WhatsApp retry handler stops retrying INVALID_NUMBER immediately."""
    assert classify_whatsapp_retry("INVALID_NUMBER", 1) == "PERMANENT_FAILURE"
    assert classify_whatsapp_retry("TIMEOUT", 1) == "RETRY_SCHEDULED"
