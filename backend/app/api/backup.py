"""Authenticated personal backup export, preview, and restore endpoints."""

import hmac
import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.auth import get_current_user, require_csrf
from backend.app.core.database import get_db
from backend.app.schemas.auth import UserSafeDetails
from backend.app.schemas.backup import (
    BackupPreviewResponse,
    BackupRestoreResponse,
    PersonalBackup,
)
from backend.app.services.backup import (
    RESTORE_CONFIRMATION_PHRASE,
    export_personal_backup,
    parse_personal_backup,
    preview_personal_restore,
    restore_personal_backup,
)

router = APIRouter(prefix="/api/backup", tags=["personal backup"])
MAX_BACKUP_UPLOAD_BYTES = 5 * 1024 * 1024
JSON_MEDIA_TYPES = frozenset(
    {"application/json", "application/vnd.mymoney.personal-backup+json"}
)


def _set_private_response_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"


async def _read_backup(request: Request) -> PersonalBackup:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in JSON_MEDIA_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Send the backup file as JSON.",
        )
    content_encoding = request.headers.get("content-encoding", "identity").lower()
    if content_encoding not in {"", "identity"}:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Compressed backup uploads are not supported.",
        )

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid content length.",
            ) from None
        if declared_size < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid content length.",
            )
        if declared_size > MAX_BACKUP_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Backup file exceeds the 5 MiB upload limit.",
            )

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BACKUP_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Backup file exceeds the 5 MiB upload limit.",
            )
    if not body:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Backup file is empty.",
        )
    return parse_personal_backup(bytes(body))


@router.get("/export")
async def download_personal_backup(
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    backup = await export_personal_backup(current_user.user_id, session)
    content = json.dumps(
        backup.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    filename = f"mymoney-backup-{backup.exported_at:%Y%m%dT%H%M%SZ}.json"
    download = StreamingResponse(
        iter([content]),
        media_type="application/vnd.mymoney.personal-backup+json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
    _set_private_response_headers(download)
    return download


@router.post("/preview", response_model=BackupPreviewResponse)
async def preview_backup_restore(
    request: Request,
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> BackupPreviewResponse:
    backup = await _read_backup(request)
    _set_private_response_headers(response)
    return await preview_personal_restore(current_user.user_id, backup, session)


@router.post("/restore", response_model=BackupRestoreResponse)
async def restore_backup(
    request: Request,
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> BackupRestoreResponse:
    confirmation = request.headers.get("X-Backup-Confirmation", "")
    if not hmac.compare_digest(confirmation, RESTORE_CONFIRMATION_PHRASE):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit backup restore confirmation is required.",
        )
    backup = await _read_backup(request)
    _set_private_response_headers(response)
    return await restore_personal_backup(
        current_user.user_id,
        backup,
        session,
    )
