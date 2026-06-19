"""
Autenticacion simple por contrasena.

POST /api/v1/auth/login   → devuelve token si la contrasena es correcta
GET  /api/v1/auth/verify  → indica si el auth esta habilitado

Rate limit: max 10 intentos de login por minuto por IP.
"""
import asyncio
import hashlib
import secrets

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel

from app.config import get_settings
from app.limiter import limiter

router = APIRouter(prefix="/auth", tags=["auth"])


def make_token(password: str, secret: str) -> str:
    return hashlib.sha256(f"{secret}:{password}".encode()).hexdigest()


def check_token(token: str) -> bool:
    s = get_settings()
    if not s.admin_password:
        return True  # Auth deshabilitado
    expected = make_token(s.admin_username.lower() + s.admin_password, s.secret_key)
    return secrets.compare_digest(token, expected)


class LoginRequest(BaseModel):
    username: str
    password: str


@router.post("/login")
@limiter.limit("10/minute")
async def login(request: Request, req: LoginRequest = Body(...)):
    s = get_settings()
    if not s.admin_password:
        return {"token": "no-auth"}
    # Comparación constant-time (anti timing-attack) sobre hashes derivados
    expected = make_token(s.admin_username.strip().lower() + s.admin_password, s.secret_key)
    provided = make_token(req.username.strip().lower() + req.password, s.secret_key)
    if not secrets.compare_digest(provided, expected):
        await asyncio.sleep(0.4)  # encarece la fuerza bruta sin molestar al usuario real
        raise HTTPException(status_code=401, detail="Usuario o contrasena incorrectos")
    return {"token": make_token(s.admin_username.lower() + s.admin_password, s.secret_key)}


@router.get("/verify")
async def verify():
    s = get_settings()
    return {"auth_enabled": bool(s.admin_password), "environment": s.environment}
