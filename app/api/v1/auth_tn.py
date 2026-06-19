"""
OAuth callback para Tiendanube.

Flujo:
  1. Usuario abre  /auth/tn/start  (redirige a TN para autorizar)
  2. TN redirige a /auth/tn/callback?code=...
  3. El endpoint intercambia el code por token y lo guarda en DB (app_settings)
  4. Muestra pantalla de éxito

Nota: los tokens de TN no expiran (no hay refresh_token). El access_token
queda válido hasta que se desinstale/revoque la app.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import text

from app.config import get_settings
from app.database import SyncSessionLocal

router = APIRouter(tags=["auth-tn"])

TN_TOKEN_URL = "https://www.tiendanube.com/apps/authorize/token"

_SUCCESS_HTML = """<!doctype html>
<html><head><meta charset="utf-8">
<style>body{{font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;background:#0f0f13;color:#e4e4f0}}
.box{{text-align:center;padding:40px;border-radius:16px;background:#1a1a24;border:1px solid #2a2a3a}}
.ok{{font-size:48px;margin-bottom:16px}}.title{{font-size:20px;font-weight:700;margin-bottom:8px}}
.sub{{font-size:13px;color:#888;margin-bottom:24px}}.btn{{display:inline-block;padding:10px 24px;background:#6366f1;color:#fff;border-radius:8px;text-decoration:none;font-weight:600}}</style>
</head><body>
<div class="box">
  <div class="ok">✓</div>
  <div class="title">Tiendanube conectada</div>
  <div class="sub">Tienda #{store_id} · token con escritura guardado · {ts}</div>
  <a class="btn" href="/connections.html">Ir a Conexiones</a>
</div>
</body></html>"""

_ERROR_HTML = """<!doctype html>
<html><head><meta charset="utf-8">
<style>body{{font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;background:#0f0f13;color:#e4e4f0}}
.box{{text-align:center;padding:40px;border-radius:16px;background:#1a1a24;border:1px solid #2a2a3a}}
.err{{font-size:48px;margin-bottom:16px}}.title{{font-size:20px;font-weight:700;margin-bottom:8px;color:#ff4d6d}}
.sub{{font-size:13px;color:#888;margin-bottom:24px;max-width:420px}}.btn{{display:inline-block;padding:10px 24px;background:#6366f1;color:#fff;border-radius:8px;text-decoration:none;font-weight:600}}</style>
</head><body>
<div class="box">
  <div class="err">✗</div>
  <div class="title">Error al conectar Tiendanube</div>
  <div class="sub">{error}</div>
  <a class="btn" href="/connections.html">Volver</a>
</div>
</body></html>"""


def save_tn_token(access_token: str, store_id: str | None = None) -> None:
    """Guarda el token de TN en app_settings."""
    with SyncSessionLocal() as db:
        db.execute(text("""
            INSERT INTO app_settings (key, value, updated_at)
            VALUES ('tn_access_token', :v, NOW())
            ON CONFLICT (key) DO UPDATE SET value=:v, updated_at=NOW()
        """), {"v": access_token})
        if store_id:
            db.execute(text("""
                INSERT INTO app_settings (key, value, updated_at)
                VALUES ('tn_store_id', :v, NOW())
                ON CONFLICT (key) DO UPDATE SET value=:v, updated_at=NOW()
            """), {"v": str(store_id)})
        db.commit()
    get_settings.cache_clear()


def get_tn_token_from_db(key: str = "tn_access_token") -> str | None:
    """Lee un valor de app_settings desde DB. None si no existe."""
    try:
        with SyncSessionLocal() as db:
            row = db.execute(
                text("SELECT value FROM app_settings WHERE key=:k"),
                {"k": key},
            ).fetchone()
            return row[0] if row else None
    except Exception:
        return None


@router.get("/auth/tn/start")
async def tn_authorize():
    """Redirige al usuario a la pantalla de autorización de TN."""
    s = get_settings()
    if not s.tn_client_id:
        return HTMLResponse(
            _ERROR_HTML.format(error="Falta TN_CLIENT_ID en las variables de entorno."),
            status_code=400,
        )
    # TN: el redirect_uri se toma del configurado en el portal de la app.
    return RedirectResponse(
        f"https://www.tiendanube.com/apps/{s.tn_client_id}/authorize"
    )


@router.get("/auth/tn/callback")
async def tn_callback(request: Request):
    """Recibe el code de TN, lo intercambia por token y lo guarda en DB."""
    code = request.query_params.get("code")
    error = request.query_params.get("error")

    if error or not code:
        msg = error or "No se recibió código de autorización"
        return HTMLResponse(_ERROR_HTML.format(error=msg), status_code=400)

    s = get_settings()
    if not s.tn_client_id or not s.tn_client_secret:
        return HTMLResponse(
            _ERROR_HTML.format(error="Faltan TN_CLIENT_ID / TN_CLIENT_SECRET en el entorno."),
            status_code=400,
        )

    try:
        payload = json.dumps({
            "client_id": s.tn_client_id,
            "client_secret": s.tn_client_secret,
            "grant_type": "authorization_code",
            "code": code,
        }).encode()
        req = urllib.request.Request(
            TN_TOKEN_URL,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        resp = urllib.request.urlopen(req, timeout=30)
        data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")[:200]
        return HTMLResponse(_ERROR_HTML.format(error=f"HTTP {exc.code}: {body}"), status_code=500)
    except Exception as exc:
        return HTMLResponse(_ERROR_HTML.format(error=str(exc)[:200]), status_code=500)

    access_token = data.get("access_token")
    store_id = data.get("user_id")

    if not access_token:
        return HTMLResponse(
            _ERROR_HTML.format(error=f"TN no devolvió access_token: {data}"),
            status_code=500,
        )

    save_tn_token(access_token, store_id)

    ts = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    return HTMLResponse(_SUCCESS_HTML.format(store_id=store_id, ts=ts))
