from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from app.limiter import limiter

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.database import engine, Base
from app.models import *  # noqa: F401  (registra las tablas en Base.metadata)
from app.api.v1.router import router
from app.api.v1.auth_ml import router as ml_auth_router
from app.api.v1.auth_tn import router as tn_auth_router
from app.config import get_settings

scheduler = AsyncIOScheduler()


def _scheduled_sync():
    """Sync semanal ML + TN: SOLO mes anterior + actual (corrige el mes recién
    cerrado con fees reales). Nunca toda la historia."""
    from datetime import date
    from app.services.ml_sync import run_full_sync
    from app.services.tn_sync import run_full_tn_sync
    today = date.today()
    py, pm = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    try:
        run_full_sync(py, pm)
    except Exception as exc:
        print(f"[scheduler] Error ML sync: {exc}")
    try:
        run_full_tn_sync(py, pm)
    except Exception as exc:
        print(f"[scheduler] Error TN sync: {exc}")


def _monthly_billing_rebuild():
    """Cierre de mes (día 3, 05:00 UTC): reconstruye el mes anterior con los cargos
    reales de la API de facturación de ML y lo deja protegido contra re-syncs."""
    from datetime import date
    from app.api.v1.sync import _rebuild_ml_month_sync
    today = date.today()
    py, pm = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    try:
        stats = _rebuild_ml_month_sync(py, pm, dry_run=False)
        print(f"[scheduler] Rebuild facturación {py}-{pm:02d}: {stats.get('totales')}")
    except Exception as exc:
        print(f"[scheduler] Error rebuild facturación {py}-{pm:02d}: {exc}")


async def _weekly_sync_job():
    """Sync semanal pesada → en threadpool para no bloquear el loop."""
    from fastapi.concurrency import run_in_threadpool
    await run_in_threadpool(_scheduled_sync)


async def _run_migrations(db_engine):
    """Agrega columnas nuevas a monthly_sales/products (idempotente, cada ALTER en
    su propia transacción)."""
    from sqlalchemy import text
    migrations = [
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS tn_product_id VARCHAR(30)",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS extra_tn_ids VARCHAR(255)",
        "ALTER TABLE monthly_sales ADD COLUMN IF NOT EXISTS tn_fees NUMERIC(14, 2) NOT NULL DEFAULT 0",
        "ALTER TABLE monthly_sales ADD COLUMN IF NOT EXISTS costo_venta_tn NUMERIC(14, 2) NOT NULL DEFAULT 0",
        "ALTER TABLE monthly_sales ADD COLUMN IF NOT EXISTS ingreso_envio NUMERIC(14, 2) NOT NULL DEFAULT 0",
    ]
    for sql in migrations:
        try:
            async with db_engine.begin() as conn:
                await conn.execute(text(sql))
        except Exception as exc:
            print(f"[migration] '{sql[:60]}...' → {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    if s.environment == "production" and s.secret_key == "valsho-default-secret-change-in-production":
        raise RuntimeError("SECRET_KEY no puede ser el valor por defecto en producción. Configurá SECRET_KEY.")

    # Crear tablas
    try:
        from app.database import sync_engine
        import asyncio
        await asyncio.to_thread(Base.metadata.create_all, sync_engine)
        print("[startup] Tablas creadas/verificadas.")
    except Exception as exc:
        print(f"[startup] ADVERTENCIA create_all: {exc}")

    try:
        await _run_migrations(engine)
        print("[startup] Migraciones OK.")
    except Exception as exc:
        print(f"[startup] ADVERTENCIA migraciones: {exc}")

    # Scheduler: sync semanal + cierre de mes (sin pollers de stock)
    try:
        scheduler.add_job(
            _weekly_sync_job,
            CronTrigger(day_of_week="mon", hour=3, minute=0),
            id="weekly_sync", replace_existing=True, max_instances=1,
        )
        scheduler.add_job(
            _monthly_billing_rebuild,
            CronTrigger(day=3, hour=5, minute=0),
            id="monthly_billing_rebuild", replace_existing=True, max_instances=1,
            misfire_grace_time=3600,
        )
        if s.enable_scheduler:
            scheduler.start()
            print("[scheduler] OK — sync ML/TN lunes 03:00 | cierre de mes día 3 05:00")
        else:
            print("[scheduler] DESACTIVADO (ENABLE_SCHEDULER=false)")
    except Exception as exc:
        print(f"[scheduler] ADVERTENCIA: {exc}")

    yield

    try:
        scheduler.shutdown(wait=False)
    except Exception:
        pass


app = FastAPI(title="Dashboard Finanzas API", version="1.0.0", lifespan=lifespan)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

s = get_settings()
origins = [o.strip() for o in s.allowed_origins.split(",")] if s.allowed_origins != "*" else ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "PUT", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request as StarletteRequest


class NoCacheAPIMiddleware(BaseHTTPMiddleware):
    """Impide que el browser cachée respuestas de la API."""
    async def dispatch(self, request: StarletteRequest, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return response


app.add_middleware(NoCacheAPIMiddleware)

app.include_router(router)
app.include_router(ml_auth_router)   # /auth/ml/start y /auth/ml/callback
app.include_router(tn_auth_router)   # /auth/tn/start y /auth/tn/callback


@app.get("/health")
async def health():
    from sqlalchemy import text
    checks: dict = {"status": "ok"}
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {str(exc)[:80]}"
        checks["status"] = "degraded"
    checks["scheduler"] = "ok" if scheduler.running else "not_running"
    return JSONResponse(checks, status_code=200 if checks["status"] == "ok" else 503)


# Estáticos (dashboard + conexiones). Debe ir al final.
static_dir = Path(__file__).parent.parent / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")
