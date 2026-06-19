from collections.abc import AsyncGenerator
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import Header, HTTPException
from app.database import AsyncSessionLocal


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def require_auth(authorization: str | None = Header(default=None)) -> None:
    """Valida el token Bearer. No hace nada si ADMIN_PASSWORD no está configurado."""
    from app.config import get_settings
    from app.api.v1.auth import check_token
    s = get_settings()
    if not s.admin_password:
        return  # Auth deshabilitado en local
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="No autorizado")
    token = authorization.split(" ", 1)[1]
    if not check_token(token):
        raise HTTPException(status_code=401, detail="Token inválido")
