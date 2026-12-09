"""Local PDF statement parsing tests; no database or external service is used."""

import hashlib
import uuid
from io import BytesIO

import pytest
from fastapi import HTTPException
from pypdf import PdfWriter

from backend.app.services.statement_import import (
    MAX_PDF_BYTES,
    _statement_id,
    _verify_statement_id,
    parse_statement_text,
    preview_statement_pdf,
)


def test_statement_parser_extracts_debit_and_marks_uncertain_category():
    rows, warnings = parse_statement_text(
        "2026-12-01 Corner Market DEBIT 1,250\n"
        "03/04/2026 Cafe purchase 350"
    )

    assert len(rows) == 2
    assert rows[0].date.isoformat() == "2026-12-01"
    assert rows[0].description == "Corner Market"
    assert rows[0].amount == 1250
    assert rows[0].category == "Others"
    assert rows[0].requires_review is True
    assert rows[1].date is None
    assert rows[1].requires_review is True
    assert not warnings


def test_statement_parser_skips_ambiguous_amounts_and_credits():
    rows, warnings = parse_statement_text(
        "2026-12-03 Grocery DEBIT 100 200\n"
        "2026-12-04 Refund CREDIT 50"
    )

    assert rows == []
    assert len(warnings) == 2
    assert any("ambiguous" in warning for warning in warnings)
    assert any("credit" in warning for warning in warnings)


def test_statement_preview_signature_is_bound_to_account(monkeypatch):
    monkeypatch.setenv(
        "AUTH_CSRF_HMAC_SECRET",
        "statement-import-unit-test-secret-with-at-least-32-bytes",
    )
    pdf_bytes = b"%PDF-1.7 safe sample"
    owner_id = uuid.uuid4()
    statement_id = _statement_id(owner_id, pdf_bytes)

    assert _verify_statement_id(owner_id, statement_id) == hashlib.sha256(pdf_bytes).hexdigest()
    with pytest.raises(HTTPException) as error:
        _verify_statement_id(uuid.uuid4(), statement_id)
    assert error.value.status_code == 403


def test_preview_rejects_non_pdf_oversized_and_malformed_inputs():
    cases = [
        (b"not a pdf", 415),
        (b"%PDF-" + b"x" * MAX_PDF_BYTES, 413),
        (b"%PDF-1.7 malformed", 422),
    ]
    for contents, status_code in cases:
        with pytest.raises(HTTPException) as error:
            preview_statement_pdf(contents, uuid.uuid4())
        assert error.value.status_code == status_code


def test_preview_rejects_encrypted_and_image_only_pdfs():
    encrypted_writer = PdfWriter()
    encrypted_writer.add_blank_page(width=100, height=100)
    encrypted_writer.encrypt("test-password")
    encrypted = BytesIO()
    encrypted_writer.write(encrypted)

    image_only_writer = PdfWriter()
    image_only_writer.add_blank_page(width=100, height=100)
    image_only = BytesIO()
    image_only_writer.write(image_only)

    with pytest.raises(HTTPException) as encrypted_error:
        preview_statement_pdf(encrypted.getvalue(), uuid.uuid4())
    assert encrypted_error.value.status_code == 422
    assert "Password-protected" in encrypted_error.value.detail

    with pytest.raises(HTTPException) as image_error:
        preview_statement_pdf(image_only.getvalue(), uuid.uuid4())
    assert image_error.value.status_code == 422
    assert "Image-only" in image_error.value.detail
