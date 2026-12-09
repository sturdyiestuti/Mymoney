"""Database session management with environment-specific PostgreSQL settings."""

from collections.abc import AsyncGenerator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from backend.app.core.config import settings

settings.validate_runtime_configuration()
database_configuration = settings.get_database_configuration()

engine = create_async_engine(
    database_configuration.url,
    echo=False,
    future=True,
    pool_pre_ping=True,
    pool_size=database_configuration.pool_size,
    max_overflow=database_configuration.max_overflow,
    pool_timeout=database_configuration.pool_timeout,
    pool_recycle=database_configuration.pool_recycle,
    connect_args=dict(database_configuration.connect_args),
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
