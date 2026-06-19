from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy import MetaData, create_engine

from app.config import get_settings

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _normalize_async_url(url: str) -> tuple[str, dict]:
    """Convierte la URL al dialecto asyncpg y arma connect_args apropiados."""
    kwargs: dict = {}
    # Railway Postgres devuelve "postgresql://" sin dialecto — agregar asyncpg
    if url.startswith("postgresql://") or url.startswith("postgres://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    # Limpiar query params que asyncpg no entiende
    url = url.split("?")[0]
    return url, kwargs


def _normalize_sync_url(url: str) -> str:
    """Convierte la URL al dialecto psycopg2."""
    url = url.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
    url = url.replace("postgresql://", "postgresql+psycopg2://", 1)
    url = url.replace("postgres://", "postgresql+psycopg2://", 1)
    return url


def get_engine():
    settings = get_settings()
    url, extra = _normalize_async_url(settings.database_url)
    return create_async_engine(url, echo=settings.db_echo, pool_pre_ping=True, **extra)


engine = get_engine()

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


def get_sync_engine():
    settings = get_settings()
    url = _normalize_sync_url(settings.sync_database_url)
    return create_engine(url, echo=settings.db_echo)


sync_engine = get_sync_engine()

SyncSessionLocal = sessionmaker(
    sync_engine,
    expire_on_commit=False,
    autoflush=True,
)
