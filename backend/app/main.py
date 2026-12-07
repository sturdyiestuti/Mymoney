"""Separate FastAPI application for the modular authentication backend."""

from fastapi import FastAPI

from backend.app.api.auth import router as auth_router
from backend.app.api.finance import router as finance_router
from backend.app.api.planning import router as planning_router
from backend.app.api.journal import router as journal_router
from backend.app.api.analytics import router as analytics_router
from backend.app.api.backup import router as backup_router


def create_app() -> FastAPI:
    application = FastAPI(title="MyMoney API")
    application.include_router(auth_router)
    application.include_router(finance_router)
    application.include_router(planning_router)
    application.include_router(journal_router)
    application.include_router(analytics_router)
    application.include_router(backup_router)
    return application


app = create_app()
