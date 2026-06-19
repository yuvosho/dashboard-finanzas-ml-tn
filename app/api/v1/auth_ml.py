"""
OAuth callback para MercadoLibre.
Permite renovar el access_token sin intervención manual.

Flujo:
  1. Usuario abre  /auth/ml/start  (redirige a ML)
  2. ML redirige a /auth/ml/callback?code=TG-...
  3. El endpoint intercambia el code por token y lo guarda en DB
  4. Redirige al panel con mensaje de éxito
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

router = APIRouter(tags=["auth-ml"])

_SUCCESS_HTML = """<!doctype html>
<html><head><meta charset="utf-8">
<style>body{{font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;background:#0f0f13;color:#e4e4f0}}
.box{{text-align:center;padding:40px;border-radius:16px;background:#1a1a24;border:1px solid #2a2a3a}}
.ok{{font-size:48px;margin-bottom:16px}}.title{{font-size:20px;font-weight:700;margin-bottom:8px}}
.sub{{font-size:13px;color:#888;margin-bottom:24px}}.btn{{display:inline-block;padding:10px 24px;background:#6366f1;color:#fff;border-radius:8px;text-decoration:none;font-weight:600}}</style>
</head><body>
<div class="box">
  <div class="ok">✓</div>
  <div class="title">Token de MercadoLibre renovado</div>
  <div class="sub">Válido por 6 horas · {ts}</div>
  <a class="btn" href="/">Volver al panel</a>
</div>
</body></html>"""

_ERROR_HTML = """<!doctype html>
<html><head><meta charset="utf-8">
<style>body{{font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;background:#0f0f13;color:#e4e4f0}}
.box{{text-align:center;padding:40px;border-radius:16px;background:#1a1a24;border:1px solid #2a2a3a}}
.err{{font-size:48px;margin-bottom:16px}}.title{{font-size:20px;font-weight:700;margin-bottom:8px;color:#ff4d6d}}
.sub{{font-size:13px;color:#888;margin-bottom:24px}}.btn{{display:inline-block;padding:10px 24px;background:#6366f1;color:#fff;border-radius:8px;text-decoration:none;font-weight:600}}</style>
</head><body>
<div class="box">
  <div class="err">✗</div>
  <div class="title">Error al renovar token</div>
  <div class="sub">{error}</div>
  <a class="btn" href="/">Volver al panel</a>
</div>
</body></html>"""


def save_ml_token(access_token: str, refresh_token: str | None = None) -> None:
    """Guarda el token de ML en la tabla app_settings."""
    with SyncSessionLocal() as db:
        db.execute(text("""
            INSERT INTO app_settings (key, value, updated_at)
            VALUES ('ml_access_token', :v, NOW())
            ON CONFLICT (key) DO UPDATE SET value=:v, updated_at=NOW()
        """), {"v": access_token})
        if refresh_token:
            db.execute(text("""
                INSERT INTO app_settings (key, value, updated_at)
                VALUES ('ml_refresh_token', :v, NOW())
                ON CONFLICT (key) DO UPDATE SET value=:v, updated_at=NOW()
            """), {"v": refresh_token})
        db.commit()
    # Invalidar cache de settings
    get_settings.cache_clear()


def get_ml_token_from_db(key: str = "ml_access_token") -> str | None:
    """Lee un valor de app_settings desde DB. Devuelve None si no existe."""
    try:
        with SyncSessionLocal() as db:
            row = db.execute(
                text("SELECT value FROM app_settings WHERE key=:k"),
                {"k": key}
            ).fetchone()
            return row[0] if row else None
    except Exception:
        return None


@router.get("/auth/ml/start")
async def ml_authorize():
    """Redirige al usuario a la página de autorización de ML."""
    s = get_settings()
    params = urllib.parse.urlencode({
        "response_type": "code",
        "client_id":     s.ml_client_id,
        "redirect_uri":  s.ml_redirect_uri,
    })
    return RedirectResponse(f"https://auth.mercadolibre.com.ar/authorization?{params}")


@router.get("/auth/ml/callback")
async def ml_callback(request: Request):
    """
    Recibe el code de ML, intercambia por token y lo guarda en DB.
    ML redirige aquí automáticamente después de que el usuario autoriza.
    """
    code = request.query_params.get("code")
    error = request.query_params.get("error")

    if error or not code:
        msg = error or "No se recibió código de autorización"
        return HTMLResponse(_ERROR_HTML.format(error=msg), status_code=400)

    s = get_settings()
    try:
        payload = urllib.parse.urlencode({
            "grant_type":    "authorization_code",
            "client_id":     s.ml_client_id,
            "client_secret": s.ml_client_secret,
            "code":          code,
            "redirect_uri":  s.ml_redirect_uri,
        }).encode()
        req = urllib.request.Request(
            "https://api.mercadolibre.com/oauth/token",
            data=payload, method="POST"
        )
        resp = urllib.request.urlopen(req, timeout=30)
        data = json.loads(resp.read().decode())
    except Exception as exc:
        return HTMLResponse(_ERROR_HTML.format(error=str(exc)[:200]), status_code=500)

    access_token  = data.get("access_token")
    refresh_token = data.get("refresh_token")

    if not access_token:
        return HTMLResponse(_ERROR_HTML.format(error="ML no devolvió access_token"), status_code=500)

    save_ml_token(access_token, refresh_token)

    ts = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    return HTMLResponse(_SUCCESS_HTML.format(ts=ts))
