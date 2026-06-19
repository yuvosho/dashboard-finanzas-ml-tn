"""
Estado de las conexiones con MercadoLibre y TiendaNube.

El alta/OAuth de cada canal lo manejan los endpoints `/auth/ml/start` y
`/auth/tn/start` (que guardan el token en `app_settings`). Acá solo se reporta el
estado para la pantalla de Conexiones.
"""
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.config import get_settings

router = APIRouter(prefix="/connections", tags=["connections"])


async def _get(db: AsyncSession, key: str) -> str | None:
    r = await db.execute(text("SELECT value FROM app_settings WHERE key=:k"), {"k": key})
    row = r.first()
    return row[0] if row else None


@router.get("/status")
async def status(db: AsyncSession = Depends(get_db)):
    """Estado de cada conexión: si está autorizada y si tiene las credenciales de app."""
    s = get_settings()
    ml_token = await _get(db, "ml_access_token")
    tn_token = await _get(db, "tn_access_token")
    tn_store = await _get(db, "tn_store_id")
    return {
        "mercadolibre": {
            "connected": bool(ml_token),
            "seller_id": s.ml_seller_id or None,
            "client_configured": bool(s.ml_client_id and s.ml_redirect_uri),
            "authorize_url": "/auth/ml/start",
        },
        "tiendanube": {
            "connected": bool(tn_token),
            "store_id": tn_store or (str(s.tn_store_id) if s.tn_store_id else None),
            "client_configured": bool(s.tn_client_id),
            "authorize_url": "/auth/tn/start",
        },
    }
