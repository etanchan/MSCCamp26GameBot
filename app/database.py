"""
database.py – async SQLAlchemy engine, session factory, and DB init helpers.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.models import Base

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,          # set True for SQL debug output
    future=True,
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def init_db() -> None:
    """Create all tables (idempotent) and drop legacy groups.steal_charges if present."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if conn.dialect.name == "sqlite":
            cols = (await conn.execute(text("PRAGMA table_info(groups)"))).all()
            if "steal_charges" in {row[1] for row in cols}:
                await conn.execute(text("ALTER TABLE groups DROP COLUMN steal_charges"))


async def get_session() -> AsyncSession:
    """FastAPI dependency – yields an async DB session."""
    async with AsyncSessionLocal() as session:
        yield session
