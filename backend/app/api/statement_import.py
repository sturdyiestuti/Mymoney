"""Authenticated PDF statement preview and explicit transaction import."""

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.auth import get_current_user, require_csrf
from backend.app.core.database import get_db
from backend.app.schemas.auth import UserSafeDetails
from backend.app.schemas.statement_import import (
    StatementImportRequest,
    StatementImportResponse,
    StatementPreviewResponse,
)
from backend.app.services.statement_import import (
    MAX_PDF_BYTES,
    import_statement_transactions,
    preview_statement_pdf,
)

router = APIRouter(prefix="/api/statement-import", tags=["PDF statement import"])


@router.post("/preview", response_model=StatementPreviewResponse)
async def preview_statement(
    file: UploadFile = File(...),
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
) -> StatementPreviewResponse:
    filename = file.filename or ""
    content_type = (file.content_type or "").split(";", 1)[0].strip().lower()
    if not filename.lower().endswith(".pdf") or content_type != "application/pdf":
        await file.close()
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Upload a PDF file using the application/pdf media type.",
        )
    try:
        content = await file.read(MAX_PDF_BYTES + 1)
        return preview_statement_pdf(content, current_user.user_id)
    finally:
        await file.close()


@router.post("/import", response_model=StatementImportResponse)
async def import_statement(
    payload: StatementImportRequest,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> StatementImportResponse:
    return await import_statement_transactions(
        current_user.user_id,
        payload,
        session,
    )
