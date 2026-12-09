"""Separate FastAPI application for the modular authentication backend."""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError

from backend.app.api.auth import router as auth_router
from backend.app.api.demo import router as demo_router
from backend.app.api.finance import router as finance_router
from backend.app.api.planning import router as planning_router
from backend.app.api.journal import router as journal_router
from backend.app.api.analytics import router as analytics_router
from backend.app.api.backup import router as backup_router
from backend.app.api.statement_import import router as statement_import_router
from backend.app.core.config import settings
from backend.app.core.database import async_session_factory
from backend.app.services.demo import cleanup_expired_demo_workspaces
from backend.app.web import router as website_router

PROJECT_ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)


async def _demo_cleanup_loop() -> None:
    while True:
        try:
            async with async_session_factory() as session:
                await cleanup_expired_demo_workspaces(session)
        except SQLAlchemyError:
            logger.exception("Expired demo workspace cleanup failed.")
        await asyncio.sleep(3600)


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        cleanup_task = None
        if settings.get_application_environment() == "production":
            cleanup_task = asyncio.create_task(_demo_cleanup_loop())
        try:
            yield
        finally:
            if cleanup_task is not None:
                cleanup_task.cancel()
                try:
                    await cleanup_task
                except asyncio.CancelledError:
                    pass

    application = FastAPI(title="MyMoney", lifespan=lifespan)
    application.mount(
        "/static",
        StaticFiles(directory=str(PROJECT_ROOT / "static")),
        name="static",
    )
    application.include_router(auth_router)
    application.include_router(finance_router)
    application.include_router(planning_router)
    application.include_router(journal_router)
    application.include_router(analytics_router)
    application.include_router(backup_router)
    application.include_router(demo_router)
    application.include_router(statement_import_router)
    application.include_router(website_router)
    return application


app = create_app()
