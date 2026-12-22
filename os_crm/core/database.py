from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from os_crm.core.config import settings
from os_crm.model.base import Base

engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
SessionFactory = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with SessionFactory() as session:
        yield session


async def dispose_engine() -> None:
    await engine.dispose()


__all__ = ["Base", "SessionFactory", "dispose_engine", "engine", "get_db"]
