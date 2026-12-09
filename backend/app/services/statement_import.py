"""Local-only PDF text extraction and user-confirmed transaction imports."""

import hashlib
import hmac
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from io import BytesIO
from uuid import UUID

from fastapi import HTTPException, status
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import ConfigurationError, settings
from backend.app.models import Spending
from backend.app.schemas.statement_import import (
    StatementImportRequest,
    StatementImportResponse,
    StatementPreviewResponse,
    StatementTransactionPreview,
)

MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_STATEMENT_ROWS = 500
DATE_PATTERN = re.compile(
    r"(?<!\d)(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
    r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})(?!\d)"
)
AMOUNT_PATTERN = re.compile(
    r"(?<![\w/])(?:\(\s*\d[\d,]*(?:\.\d{1,2})?\s*\)|"
    r"[+-]?\d[\d,]*(?:\.\d{1,2})?)(?!\w)"
)
CATEGORY_TERMS = {
    "Transport": ("uber", "taxi", "fuel", "bus", "train", "metro", "parking"),
    "Date": ("restaurant", "cafe", "coffee", "dining", "food"),
    "Clothes": ("clothing", "apparel", "garment", "shoes"),
    "Education": ("school", "tuition", "course", "bookstore", "education"),
    "Medicine": ("pharmacy", "medicine", "chemist", "clinic"),
    "Home": ("grocery", "supermarket", "utility", "electricity", "home"),
    "Supplies": ("stationery", "office supply", "supplies"),
    "Health": ("hospital", "health", "doctor", "medical"),
    "Gift": ("gift", "donation"),
}


def _statement_id(user_id: UUID, pdf_bytes: bytes) -> str:
    digest = hashlib.sha256(pdf_bytes).hexdigest()
    try:
        secret = settings.get_auth_csrf_hmac_secret()
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Statement import is not configured.",
        ) from error
    message = f"statement-import:{user_id}:{digest}".encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return f"{digest}.{signature}"


def _verify_statement_id(user_id: UUID, value: str) -> str:
    digest, signature = value.split(".", 1)
    try:
        secret = settings.get_auth_csrf_hmac_secret()
    except ConfigurationError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Statement import is not configured.",
        ) from error
    message = f"statement-import:{user_id}:{digest}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This statement preview is invalid for the signed-in account.",
        )
    return digest


def _parse_date(raw_value: str) -> tuple[date | None, bool]:
    value = raw_value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", value):
            return date.fromisoformat(value), False
        if re.fullmatch(r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}", value):
            for pattern in ("%d %b %Y", "%d %B %Y"):
                try:
                    return datetime.strptime(value, pattern).date(), False
                except ValueError:
                    continue
            return None, True
        parts = re.split(r"[/-]", value)
        if len(parts) == 3:
            first, second, year = (int(part) for part in parts)
            if year < 100:
                year += 2000 if year < 70 else 1900
            if first <= 12 and second <= 12:
                return None, True
            if first > 12:
                return date(year, second, first), False
            return date(year, first, second), False
    except (ValueError, OverflowError):
        return None, True
    return None, True


def _parse_amount(raw_value: str) -> tuple[int | None, bool]:
    value = raw_value.strip()
    negative = value.startswith("-") or value.startswith("(")
    normalized = value.strip("()").lstrip("+-").replace(",", "")
    try:
        amount = Decimal(normalized)
    except InvalidOperation:
        return None, False
    if amount <= 0 or amount != amount.to_integral_value():
        return None, False
    return int(amount), negative


def _category_for(description: str) -> tuple[str, str, bool]:
    normalized = description.casefold()
    for category, terms in CATEGORY_TERMS.items():
        if any(term in normalized for term in terms):
            return category, "medium", False
    return "Others", "low", True


def parse_statement_text(text: str) -> tuple[list[StatementTransactionPreview], list[str]]:
    transactions: list[StatementTransactionPreview] = []
    warnings: list[str] = []
    for source_index, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        date_match = DATE_PATTERN.search(stripped)
        if date_match is None:
            continue
        remaining = stripped[: date_match.start()] + " " + stripped[date_match.end() :]
        amount_matches = list(AMOUNT_PATTERN.finditer(remaining))
        if len(amount_matches) != 1:
            warnings.append(
                f"Line {source_index + 1}: transaction amount was ambiguous and was not imported."
            )
            continue
        amount_match = amount_matches[0]
        amount, is_negative = _parse_amount(amount_match.group())
        if amount is None:
            warnings.append(
                f"Line {source_index + 1}: amount was not a supported whole positive value."
            )
            continue

        description = (
            remaining[: amount_match.start()] + " " + remaining[amount_match.end() :]
        )
        description = re.sub(r"\b(?:DR|DEBIT|CR|CREDIT)\b", " ", description, flags=re.I)
        description = " ".join(description.split()).strip(" -|")
        if not description:
            warnings.append(f"Line {source_index + 1}: description was missing.")
            continue

        parsed_date, ambiguous_date = _parse_date(date_match.group())
        category, confidence, uncertain_category = _category_for(description)
        explicit_debit = bool(re.search(r"\b(?:DR|DEBIT)\b", stripped, re.I))
        is_credit = bool(re.search(r"\b(?:CR|CREDIT)\b", stripped, re.I))
        if is_credit:
            warnings.append(f"Line {source_index + 1}: credit entry was not treated as spending.")
            continue
        requires_review = (
            ambiguous_date
            or uncertain_category
            or (not is_negative and not explicit_debit)
            or len(description) > 200
        )
        if len(description) > 200:
            description = description[:200]
        transactions.append(
            StatementTransactionPreview(
                source_index=source_index,
                date=parsed_date,
                description=description,
                amount=amount,
                category=category,
                confidence=confidence,
                requires_review=requires_review,
            )
        )
        if len(transactions) >= MAX_STATEMENT_ROWS:
            warnings.append("Additional statement rows were omitted after the 500-row limit.")
            break
    return transactions, warnings[:100]


def preview_statement_pdf(
    pdf_bytes: bytes,
    user_id: UUID,
) -> StatementPreviewResponse:
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="PDF exceeds the 10 MiB upload limit.")
    if not pdf_bytes.startswith(b"%PDF-"):
        raise HTTPException(status_code=415, detail="Upload a valid PDF statement.")
    try:
        reader = PdfReader(BytesIO(pdf_bytes), strict=True)
        if reader.is_encrypted:
            raise HTTPException(
                status_code=422,
                detail="Password-protected PDFs are not supported. Remove the password and try again.",
            )
        if len(reader.pages) > MAX_PDF_PAGES:
            raise HTTPException(
                status_code=413,
                detail="PDF exceeds the 100-page processing limit.",
            )
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except HTTPException:
        raise
    except (PdfReadError, OSError, ValueError) as error:
        raise HTTPException(
            status_code=422,
            detail="The PDF could not be read. Check that the file is not malformed or password-protected.",
        ) from error

    if not text.strip():
        raise HTTPException(
            status_code=422,
            detail="No selectable text was found. Image-only statements are not imported; OCR is not used.",
        )
    transactions, warnings = parse_statement_text(text)
    if not transactions:
        warnings.append("No transaction rows with a clear date and amount were found.")
    return StatementPreviewResponse(
        statement_id=_statement_id(user_id, pdf_bytes),
        transactions=transactions,
        warnings=warnings[:100],
    )


async def import_statement_transactions(
    user_id: UUID,
    payload: StatementImportRequest,
    session: AsyncSession,
) -> StatementImportResponse:
    digest = _verify_statement_id(user_id, payload.statement_id)
    imported = 0
    duplicates = 0
    async with session.begin():
        for transaction in payload.transactions:
            fingerprint = hashlib.sha256(
                f"{digest}:{transaction.source_index}".encode("ascii")
            ).hexdigest()
            statement = (
                insert(Spending)
                .values(
                    user_id=user_id,
                    amount=transaction.amount,
                    date=transaction.date,
                    category=transaction.category,
                    description=transaction.description.strip(),
                    import_fingerprint=fingerprint,
                )
                .on_conflict_do_nothing(
                    constraint="uq_spending_user_import_fingerprint"
                )
                .returning(Spending.id)
            )
            inserted_id = await session.scalar(statement)
            if inserted_id is None:
                duplicates += 1
            else:
                imported += 1
    return StatementImportResponse(
        imported=imported,
        duplicates_skipped=duplicates,
    )
