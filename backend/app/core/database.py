"""Database session management with verified PostgreSQL connections."""

from collections.abc import AsyncGenerator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from backend.app.core.config import settings

# Enforce safety check before initializing async engine
verified_async_url = settings.get_verified_test_db_url(async_driver=True)

engine = create_async_engine(
    verified_async_url,
    echo=False,
    future=True,
    pool_pre_ping=True,
)

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Dependency for providing tenant-scoped async database sessions."""
    async with async_session_factory() as session:
        try:
            yield session
        finally:
            await session.close()
