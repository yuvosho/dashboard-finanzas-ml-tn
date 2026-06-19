"""
Sincronización de órdenes de TiendaNube → base de datos.

Flujo:
  1. Trae todos los productos de TN y los registra/actualiza en la tabla products
     (intenta matchear por SKU con productos existentes, si no crea uno nuevo)
  2. Para cada mes (desde Jul 2025 hasta el mes actual):
     - Trae todas las órdenes con payment_status=paid
     - Agrupa por product_id de TN
     - Upsert tn_units y tn_revenue en monthly_sales
     - Recalcula unidades y facturacion (= ml + tn)

Campos que vienen de TN:
  tn_revenue  = suma de (price * quantity) de cada item de órdenes pagadas
  tn_units    = suma de quantity de cada item de órdenes pagadas

Campos que NO se tocan:
  comisiones, envio, impuestos, anulaciones  → sólo ML los maneja
  gastos, costo_venta                         → los mantiene el usuario
"""
from __future__ import annotations

import time
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import SyncSessionLocal
from app.models.product import Category, Product
from app.models.sales import MonthlySales
from app.services.tn_client import TNClient

SYNC_FROM_YEAR  = 2025
SYNC_FROM_MONTH = 7


# ── helpers ──────────────────────────────────────────────────────────────────

def _months_to_sync(year_from: int | None = None, month_from: int | None = None) -> list[tuple[int, int]]:
    """Sin parámetros: SOLO el mes actual (no más syncs de toda la historia)."""
    today = date.today()
    if year_from is None or month_from is None:
        return [(today.year, today.month)]
    result = []
    y, m = max((year_from, month_from), (SYNC_FROM_YEAR, SYNC_FROM_MONTH))
    while (y, m) <= (today.year, today.month):
        result.append((y, m))
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return result


def _get_product_name(tn_product: dict) -> str:
    """Extrae el nombre español (o el primer idioma disponible) del producto TN."""
    name = tn_product.get("name", {})
    if isinstance(name, dict):
        return name.get("es") or next(iter(name.values()), str(tn_product.get("id", "?")))
    return str(name) if name else str(tn_product.get("id", "?"))


def _get_variant_sku(tn_product: dict) -> str | None:
    """Extrae el SKU del primer variant del producto TN."""
    variants = tn_product.get("variants", [])
    if variants:
        return variants[0].get("sku") or None
    return None


def _agg_orders(orders: list[dict]) -> dict[int, dict]:
    """
    Agrupa órdenes pagadas por tn_product_id.
    Devuelve {tn_product_id: {tn_units, tn_revenue}}
    """
    agg: dict[int, dict] = {}

    for order in orders:
        for item in order.get("products", []):
            tn_pid = item.get("product_id")
            if not tn_pid:
                continue
            qty   = int(item.get("quantity") or 0)
            price = Decimal(str(item.get("price") or 0))

            if tn_pid not in agg:
                agg[tn_pid] = {"tn_units": 0, "tn_revenue": Decimal("0")}
            agg[tn_pid]["tn_units"]   += qty
            agg[tn_pid]["tn_revenue"] += price * qty

    return agg


# ── fees del gateway ─────────────────────────────────────────────────────────
# Tasas REALES de Pago Nube derivadas de los movimientos financieros del usuario
# (mayo 2026, 77 ventas): transferencia 1,815% · tarjeta/MODO/débito 7,369% ·
# costo de cuotas: 3 → 9,656% · 9 → 47,008% (cuotas absorbidas por el vendedor).
# El fee aplica sobre el TOTAL de la orden (incluye el envío que paga el cliente).
TN_RATE_TRANSFER = Decimal("0.01815")
TN_RATE_CARD = Decimal("0.07369")
TN_RATE_INSTALLMENTS = {1: Decimal("0"), 3: Decimal("0.09656"), 9: Decimal("0.47008")}
TN_RATE_MP_FALLBACK = Decimal("0.0761")  # gateway Mercado Pago sin acceso a la API


def compute_tn_order_fee(order: dict, fees_by_order: dict[str, Decimal] | None = None,
                         ml_client=None) -> Decimal:
    """
    Comisión total del gateway para una orden TN, en este orden de preferencia:
      1. Fee REAL del CSV de movimientos de Pago Nube (fees_by_order[number]).
      2. Gateway Mercado Pago → fees reales vía MP /v1/payments/{gateway_id}
         (mismo enfoque que ML); si falla, % fallback.
      3. Pago Nube sin CSV → tabla de tasas reales por medio de pago + cuotas.
    """
    number = str(order.get("number") or "")
    if fees_by_order and number in fees_by_order:
        return Decimal(str(fees_by_order[number]))

    total = Decimal(str(order.get("total") or 0))
    if total <= 0:
        return Decimal("0")

    gateway = ((order.get("gateway") or "") + " " + (order.get("gateway_name") or "")).lower()
    pd = order.get("payment_details") or {}
    method = (pd.get("method") or "").lower()
    try:
        installments = int(pd.get("installments") or 1)
    except (TypeError, ValueError):
        installments = 1

    if "mercadopago" in gateway.replace(" ", "") and ml_client is not None:
        pay_id = order.get("gateway_id")
        if pay_id:
            try:
                mp = ml_client.get_mp_payment(pay_id)
                fee = Decimal("0")
                for ch in (mp.get("charges_details") or []):
                    if (ch.get("accounts") or {}).get("from") != "collector":
                        continue
                    if ch.get("type") in ("fee", "tax"):
                        fee += Decimal(str((ch.get("amounts") or {}).get("original") or 0))
                if fee > 0:
                    return fee.quantize(Decimal("0.01"))
            except Exception:
                pass
        return (total * TN_RATE_MP_FALLBACK).quantize(Decimal("0.01"))

    if "transfer" in method or "wire" in method:
        return (total * TN_RATE_TRANSFER).quantize(Decimal("0.01"))
    cuotas = TN_RATE_INSTALLMENTS.get(installments, TN_RATE_INSTALLMENTS[3] if installments > 1 else Decimal("0"))
    return (total * (TN_RATE_CARD + cuotas)).quantize(Decimal("0.01"))


def _agg_order_fees(orders: list[dict], fees_by_order: dict[str, Decimal] | None = None,
                    ml_client=None) -> dict[int, Decimal]:
    """Fee por tn_product_id: el fee de cada orden se reparte por peso del ítem."""
    out: dict[int, Decimal] = {}
    for order in orders:
        fee = compute_tn_order_fee(order, fees_by_order, ml_client)
        if fee == 0:
            continue
        items = [(i.get("product_id"), Decimal(str(i.get("price") or 0)) * int(i.get("quantity") or 0))
                 for i in order.get("products", []) if i.get("product_id")]
        subtotal = sum((amt for _, amt in items), Decimal("0"))
        if subtotal <= 0:
            continue
        for tn_pid, amt in items:
            out[tn_pid] = out.get(tn_pid, Decimal("0")) + fee * (amt / subtotal)
    return {k: v.quantize(Decimal("0.01")) for k, v in out.items()}


# Las fees TN automáticas arrancan en junio 2026 (antes: backfill manual con CSV).
TN_FEES_FROM = (2026, 6)
# El costo de venta TN (costo_venta_tn) también arranca en junio: en meses
# anteriores el total (ML+TN) ya está cargado en costo_venta (no duplicar).
TN_COGS_FROM = (2026, 6)


# NOTA: el costo de venta de TN se calculaba con el pool FIFO del sistema de stock,
# que no forma parte del dashboard standalone. Acá el costo de venta se carga manual
# por mes (ver /sync/load-month-financials), así que no hay cálculo automático de COGS.


# ── productos ─────────────────────────────────────────────────────────────────

def ensure_tn_products(db: Session, client: TNClient) -> dict[int, int]:
    """
    Sincroniza productos de TN con la tabla products.
    Devuelve {tn_product_id: product.id}.
    """
    print("[tn_sync] Obteniendo productos de TN...")
    tn_products = client.get_all_products()

    # Categoría para productos sólo-TN
    cat = db.execute(select(Category).where(Category.slug == "tn")).scalar_one_or_none()
    if not cat:
        cat = Category(name="TiendaNube", slug="tn")
        db.add(cat)
        db.flush()

    mapping: dict[int, int] = {}

    for tn_prod in tn_products:
        tn_id = tn_prod.get("id")
        if not tn_id:
            continue

        name = _get_product_name(tn_prod)
        sku  = _get_variant_sku(tn_prod)

        # 1) Buscar por tn_product_id (ya vinculado)
        prod = db.execute(
            select(Product).where(Product.tn_product_id == str(tn_id))
        ).scalar_one_or_none()

        # 2) Buscar en extra_tn_ids (productos ML con múltiples listings de TN)
        if not prod:
            all_with_extra = db.execute(
                select(Product).where(Product.extra_tn_ids.isnot(None))
            ).scalars().all()
            for p in all_with_extra:
                if str(tn_id) in (p.extra_tn_ids or "").split(","):
                    prod = p
                    break

        # 3) Buscar por SKU (puede ser un producto ML que también está en TN)
        if not prod and sku:
            prod = db.execute(
                select(Product).where(Product.sku == sku)
            ).scalar_one_or_none()

        if prod:
            # Actualizar el vínculo TN si faltaba
            if not prod.tn_product_id:
                prod.tn_product_id = str(tn_id)
                print(f"  ~ Vinculado TN→DB: {tn_id} — {name} (sku={sku})")
        else:
            # Crear producto nuevo con origen TN
            fallback_sku = sku or f"TN-{tn_id}"
            prod = Product(
                sku=fallback_sku,
                name=name,
                tn_product_id=str(tn_id),
                category_id=cat.id,
                cost_ratio=Decimal("0.40"),
                avg_ticket_price=Decimal("0"),
                avg_units_per_month=Decimal("0"),
                ml_pct=Decimal("0.0"),
                tn_pct=Decimal("1.0"),
                active=tn_prod.get("published", True),
            )
            db.add(prod)
            db.flush()
            print(f"  + Producto TN nuevo: {tn_id} — {name}")

        mapping[tn_id] = prod.id

    db.commit()
    print(f"[tn_sync] {len(mapping)} productos TN procesados.")
    return mapping


# ── sync mensual ──────────────────────────────────────────────────────────────

def sync_tn_month(
    db: Session,
    client: TNClient,
    year: int,
    month: int,
    product_map: dict[int, int],
) -> None:
    print(f"[tn_sync] {year}-{month:02d} ...", end=" ", flush=True)
    orders = client.get_orders_for_month(year, month)
    agg    = _agg_orders(orders)

    # Fees del gateway: desde TN_FEES_FROM. El mes EN CURSO (desde julio 2026) se
    # saltea: lo cubre el estimado del dashboard real-time; al cerrar el mes esta
    # sync escribe el valor real. Si el backfill manual ya cargó fees reales del
    # CSV para un mes, NO se pisan (solo escribimos si computamos algo).
    today = date.today()
    compute_fees = (year, month) >= TN_FEES_FROM and not (
        (year, month) == (today.year, today.month) and (year, month) >= (2026, 7)
    )
    fee_by_tnpid: dict[int, Decimal] = {}
    if compute_fees:
        try:
            from app.services.ml_client import MLClient
            mlc = MLClient()
        except Exception:
            mlc = None
        fee_by_tnpid = _agg_order_fees(orders, ml_client=mlc)

    # Costo de venta TN: en la versión solo-dashboard el costo se carga manual
    # (no hay pool FIFO del stock), así que el COGS automático de TN queda apagado.
    compute_cogs = False
    cost_by_tnpid = {}

    for tn_product_id, totals in agg.items():
        prod_id = product_map.get(tn_product_id)
        if not prod_id:
            continue

        row = db.execute(
            select(MonthlySales).where(
                MonthlySales.product_id == prod_id,
                MonthlySales.year       == year,
                MonthlySales.month      == month,
            )
        ).scalar_one_or_none()

        if not row:
            row = MonthlySales(product_id=prod_id, year=year, month=month)
            db.add(row)
            db.flush()

        # Actualizar campos TN
        row.tn_units   = totals["tn_units"]
        row.tn_revenue = totals["tn_revenue"].quantize(Decimal("0.01"))
        if compute_fees:
            row.tn_fees = fee_by_tnpid.get(tn_product_id, Decimal("0"))
        if compute_cogs:
            row.costo_venta_tn = cost_by_tnpid.get(tn_product_id, Decimal("0"))

        # Recalcular totales combinados
        row.unidades    = row.ml_units + row.tn_units
        row.facturacion = (row.ml_revenue + row.tn_revenue).quantize(Decimal("0.01"))

    db.commit()
    print(f"{len(orders)} órdenes, {len(agg)} productos.")


# ── punto de entrada ──────────────────────────────────────────────────────────

def run_full_tn_sync(year_from: int | None = None, month_from: int | None = None) -> dict:
    """
    Sincroniza TiendaNube desde year_from/month_from hasta el mes actual.
    Sin parámetros: SOLO el mes actual (no más syncs de toda la historia).
    """
    start = time.time()
    client = TNClient()

    with SyncSessionLocal() as db:
        product_map = ensure_tn_products(db, client)
        months      = _months_to_sync(year_from, month_from)

        for year, month in months:
            sync_tn_month(db, client, year, month, product_map)
            time.sleep(0.3)

    elapsed = round(time.time() - start, 1)
    print(f"[tn_sync] Completado en {elapsed}s — {len(months)} meses sincronizados.")
    return {"months_synced": len(months), "months": [f"{y}-{m:02d}" for y, m in months],
            "elapsed_seconds": elapsed}
