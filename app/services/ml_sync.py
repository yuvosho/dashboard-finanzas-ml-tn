"""
Sincronización de órdenes de MercadoLibre → base de datos.

Flujo:
  1. Trae todos los items del vendedor y los registra como Product en la DB
  2. Para cada mes (desde Jul 2025 hasta el mes actual):
     - Trae todas las órdenes paid + cancelled
     - Agrupa por item_id
     - Upsert en monthly_sales

Campos que vienen de ML:
  facturacion  = suma de unit_price * quantity  (precio del producto)
  unidades     = suma de order_items[].quantity
  comisiones   = suma de order_items[].sale_fee  (comisión neta ML, sin IVA aparte)
  envio        = shipping_cost del cobro via /collections  (0 si paga el comprador)
  impuestos    = transaction_amount - net_received_amount - sale_fee - envio
                 (percepciones IIBB y retenciones que cobra ML)
  anulaciones  = facturacion de órdenes cancelled (misma lógica)

Campos que NO vienen de ML (se mantienen si ya existen en la DB):
  gastos, costo_venta
"""
from __future__ import annotations

import time
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SyncSessionLocal
from app.models.product import Category, Product
from app.models.sales import MonthlySales
from app.services.ml_client import MLClient

# Primer mes con datos reales
SYNC_FROM_YEAR  = 2025
SYNC_FROM_MONTH = 7


# ── meses protegidos (cerrados con el rebuild de facturación) ────────────────
# Una vez que un mes se reconstruyó desde la API de FACTURACIÓN de ML
# (rebuild-ml-month: cargos reales por venta), esta sync NO puede pisarle
# comisiones / envío / ingreso_envio con el método residual de MP.
# El proceso estándar queda: mes cerrado → rebuild (real) → intocable.
PROTECTED_KEY = "ml_billing_rebuilt_months"


def get_protected_months(db) -> set[str]:
    from app.models.setting import AppSetting
    row = db.get(AppSetting, PROTECTED_KEY)
    if not row or not row.value:
        return set()
    return {m.strip() for m in row.value.split(",") if m.strip()}


def add_protected_month(db, month_str: str) -> None:
    from app.models.setting import AppSetting
    months = get_protected_months(db)
    months.add(month_str)
    row = db.get(AppSetting, PROTECTED_KEY)
    if row:
        row.value = ",".join(sorted(months))
    else:
        db.add(AppSetting(key=PROTECTED_KEY, value=",".join(sorted(months))))


# ── helpers ──────────────────────────────────────────────────────────────────

def _months_to_sync(year_from: int | None = None, month_from: int | None = None) -> list[tuple[int, int]]:
    """
    Lista de (year, month) desde `year_from/month_from` hasta el mes actual.
    Sin parámetros: SOLO el mes actual (regla del usuario 2026-06: nunca más
    syncs completas de toda la historia; los meses se piden explícitos).
    """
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


def _get_order_deductions(order: dict, client) -> tuple[Decimal, Decimal, Decimal]:
    """
    Costos REALES que banca el vendedor en una orden, vía MP /v1/payments/{id}.
    Devuelve (comisiones, envío, impuestos).

    FIX envío (2026-06): el cargo type='shipping' de charges_details casi siempre
    lo FONDEA EL COMPRADOR (paga el envío aparte, va dentro de transaction_amount
    y se compensa). Contarlo como costo del vendedor inflaba las deducciones y
    hundía la utilidad de los productos baratos. El envío que el vendedor REALMENTE
    absorbe es el residual sobre lo que efectivamente perdió:

        costo_total_vendedor = transaction_amount − net_received_amount
        envío = costo_total_vendedor − comisiones − impuestos

    Si el comprador pagó el envío → residual 0. Si el vendedor da envío gratis →
    residual positivo (lo absorbió). Acotado a ≥0.

    comisiones = cargos type='fee' (porcentaje ML + cuotas + costo fijo);
    impuestos  = type='tax' (IIBB/retenciones). Solo accounts.from=='collector'.
    """
    for pay in order.get("payments", []):
        if pay.get("status") != "approved":
            continue

        mp = client.get_mp_payment(pay["id"])
        trans = Decimal(str(mp.get("transaction_amount") or pay.get("transaction_amount") or 0))
        net = Decimal(str((mp.get("transaction_details") or {}).get("net_received_amount") or 0))
        charges = mp.get("charges_details") or []

        comis = Decimal("0")
        impuestos = Decimal("0")
        for ch in charges:
            if (ch.get("accounts") or {}).get("from") != "collector":
                continue
            amount = Decimal(str((ch.get("amounts") or {}).get("original") or 0))
            ctype = ch.get("type", "")
            if ctype == "fee":
                comis += amount
            elif ctype == "tax":
                impuestos += amount

        if not charges:
            # Sin desglose: comisiones = sale_fee, impuestos = residual, envío 0.
            comis = sum(
                (Decimal(str(i.get("sale_fee") or 0)) for i in order.get("order_items", [])),
                Decimal("0"),
            )
            if net <= 0:
                col = client.get_collection(pay["id"])
                net = Decimal(str(col.get("net_received_amount") or 0))
            impuestos = max(trans - net - comis, Decimal("0")) if (net > 0 and trans > 0) else Decimal("0")
            return comis, Decimal("0"), impuestos

        # Con desglose: envío = lo que el vendedor perdió de más allá de fees+impuestos.
        if net > 0 and trans > 0:
            envio = max((trans - net) - comis - impuestos, Decimal("0"))
        else:
            # Sin net_received confiable: caer al cargo de envío bruto (comportamiento viejo)
            envio = Decimal("0")
            for ch in charges:
                if (ch.get("accounts") or {}).get("from") == "collector" and ch.get("type") == "shipping":
                    envio += Decimal(str((ch.get("amounts") or {}).get("original") or 0))
        return comis, envio, impuestos

    return Decimal("0"), Decimal("0"), Decimal("0")


def _agg_orders(orders: list[dict], client=None) -> dict[str, dict]:
    """
    Agrupa órdenes por ml_item_id y calcula totales.
    Devuelve {item_id: {unidades, facturacion, comisiones, envio, impuestos, anulaciones}}

    client: instancia de MLClient para obtener net_received_amount por orden.
            Si es None, impuestos y envio quedan en 0 (modo legacy/test).
    """
    agg: dict[str, dict] = {}

    def row(item_id: str) -> dict:
        return agg.setdefault(item_id, {
            "unidades": 0,
            "facturacion": Decimal("0"),
            "comisiones": Decimal("0"),
            "envio": Decimal("0"),
            "ingreso_envio": Decimal("0"),
            "impuestos": Decimal("0"),
            "anulaciones": Decimal("0"),
        })

    for order in orders:
        status = order.get("status", "")
        items  = order.get("order_items", [])

        for oi in items:
            item_id  = oi.get("item", {}).get("id", "UNKNOWN")
            qty      = int(oi.get("quantity") or 0)
            price    = Decimal(str(oi.get("unit_price") or 0))
            amount   = price * qty

            r = row(item_id)

            if status == "paid":
                r["unidades"]    += qty
                r["facturacion"] += amount
                # comisiones NO de sale_fee: se calculan abajo desde charges_details
                # (incluye porcentaje + cuotas + costo fijo, y queda consistente
                #  con el envío neto). Sin client (modo legacy) caemos a sale_fee.
                if not client:
                    r["comisiones"] += Decimal(str(oi.get("sale_fee") or 0))
            elif status == "cancelled":
                r["anulaciones"] += amount

        # Ingreso por envío: lo que el comprador paga de envío (suma al ingreso
        # neto). Va en payments[].shipping_cost — NO está en la facturación
        # (que es solo producto). Esto NO necesita MP, sale de la orden.
        if status == "paid":
            ship_income = sum(
                (Decimal(str(p.get("shipping_cost") or 0))
                 for p in order.get("payments", []) if p.get("status") == "approved"),
                Decimal("0"),
            )
        else:
            ship_income = Decimal("0")

        # Comisiones, envío e impuestos REALES del vendedor (MP /v1/payments)
        if status == "paid" and (client or ship_income):
            if client:
                comisiones, envio, impuestos = _get_order_deductions(order, client)
                time.sleep(0.15)  # rate-limit
            else:
                comisiones = envio = impuestos = Decimal("0")

            total_order = sum(
                Decimal(str(x.get("unit_price") or 0)) * int(x.get("quantity") or 1)
                for x in items
            )
            for oi in items:
                item_id    = oi.get("item", {}).get("id", "UNKNOWN")
                item_price = (
                    Decimal(str(oi.get("unit_price") or 0))
                    * int(oi.get("quantity") or 1)
                )
                ratio = item_price / total_order if total_order else Decimal("1")
                row(item_id)["comisiones"]    += comisiones  * ratio
                row(item_id)["envio"]         += envio       * ratio
                row(item_id)["impuestos"]     += impuestos   * ratio
                row(item_id)["ingreso_envio"] += ship_income * ratio

    return agg


# ── productos ─────────────────────────────────────────────────────────────────

def ensure_products(db: Session, client: MLClient) -> dict[str, int]:
    """
    Sincroniza la tabla products con las publicaciones de ML.
    Devuelve {ml_item_id: product.id}.
    """
    print("[sync] Obteniendo publicaciones de ML...")
    item_ids = client.get_all_item_ids()
    details  = client.get_items_details(item_ids)

    # Categoría por defecto
    cat = db.execute(select(Category).where(Category.slug == "ml")).scalar_one_or_none()
    if not cat:
        cat = Category(name="MercadoLibre", slug="ml")
        db.add(cat)
        db.flush()

    mapping: dict[str, int] = {}
    for item in details:
        ml_id = item["id"]
        title = item.get("title", ml_id)
        sku   = item.get("seller_sku") or ml_id  # usa ML ID si no hay SKU

        prod = db.execute(
            select(Product).where(Product.ml_item_id == ml_id)
        ).scalar_one_or_none()

        if not prod:
            # Buscar por SKU por si acaso
            prod = db.execute(
                select(Product).where(Product.sku == sku)
            ).scalar_one_or_none()

        if not prod:
            prod = Product(
                sku=sku,
                name=title,
                ml_item_id=ml_id,
                category_id=cat.id,
                cost_ratio=Decimal("0.40"),
                avg_ticket_price=Decimal("0"),
                avg_units_per_month=Decimal("0"),
                ml_pct=Decimal("1.0"),
                tn_pct=Decimal("0.0"),
                active=item.get("status") == "active",
            )
            db.add(prod)
            db.flush()
            print(f"  + Producto nuevo: {ml_id} — {title}")
        else:
            # Actualizar nombre y ml_item_id si faltaba
            prod.name       = title
            prod.ml_item_id = ml_id
            prod.active     = item.get("status") == "active"

        mapping[ml_id] = prod.id

    db.commit()
    print(f"[sync] {len(mapping)} productos en la DB.")
    return mapping


# ── sync mensual ──────────────────────────────────────────────────────────────

def sync_month(
    db: Session,
    client: MLClient,
    year: int,
    month: int,
    product_map: dict[str, int],
) -> None:
    print(f"[sync] {year}-{month:02d} ...", end=" ", flush=True)
    protected = f"{year:04d}-{month:02d}" in get_protected_months(db)
    if protected:
        print("(protegido: fees del rebuild de facturación, no se pisan) ", end="", flush=True)
    orders = client.get_orders_for_month(year, month)
    agg    = _agg_orders(orders, client)

    for ml_item_id, totals in agg.items():
        prod_id = product_map.get(ml_item_id)
        if not prod_id:
            # Item sin product en DB (ej: item muy antiguo borrado) — lo ignoramos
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

        # Campos de ML — siempre se pisan con datos frescos
        row.ml_units   = totals["unidades"]
        row.ml_revenue = totals["facturacion"]
        # Totales combinados (tn_units/tn_revenue pueden ser NULL en DB nueva)
        tn_u = row.tn_units   or 0
        tn_r = Decimal(str(row.tn_revenue or 0))
        row.unidades    = row.ml_units + tn_u
        row.facturacion = (row.ml_revenue + tn_r).quantize(Decimal("0.01"))
        if not protected:
            # Mes NO cerrado por rebuild: fees por el método MP (residual).
            row.comisiones    = totals["comisiones"].quantize(Decimal("0.01"))
            row.envio         = totals["envio"].quantize(Decimal("0.01"))
            row.ingreso_envio = totals["ingreso_envio"].quantize(Decimal("0.01"))
        # impuestos/anulaciones: siempre de MP/órdenes (el rebuild no los toca)
        row.impuestos     = totals["impuestos"].quantize(Decimal("0.01"))
        row.anulaciones   = totals["anulaciones"].quantize(Decimal("0.01"))
        # gastos y costo_venta NO se tocan — los mantiene el usuario

    db.commit()
    paid      = sum(1 for o in orders if o.get("status") == "paid")
    cancelled = sum(1 for o in orders if o.get("status") == "cancelled")
    print(f"{paid} pagadas, {cancelled} canceladas, {len(agg)} productos.")


# ── punto de entrada ──────────────────────────────────────────────────────────

def run_full_sync(year_from: int | None = None, month_from: int | None = None) -> dict:
    """
    Sincroniza desde year_from/month_from hasta el mes actual. Sin parámetros:
    SOLO el mes actual (no más syncs de toda la historia — pedido del usuario).
    """
    start = time.time()
    client = MLClient()

    with SyncSessionLocal() as db:
        product_map = ensure_products(db, client)
        months      = _months_to_sync(year_from, month_from)

        for year, month in months:
            sync_month(db, client, year, month, product_map)
            time.sleep(0.5)  # pausa entre meses para no saturar la API

    elapsed = round(time.time() - start, 1)
    print(f"[sync] Completado en {elapsed}s — {len(months)} meses sincronizados.")
    return {"months_synced": len(months), "months": [f"{y}-{m:02d}" for y, m in months],
            "elapsed_seconds": elapsed}
