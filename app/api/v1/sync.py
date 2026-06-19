"""
Endpoints para sincronización manual.

POST /api/v1/sync/ml          → sync completa con MercadoLibre (background)
POST /api/v1/sync/tn          → sync completa con TiendaNube (background)
POST /api/v1/sync/all         → ML + TN en secuencia (background)
GET  /api/v1/sync/status      → estado de la última sync
"""
from __future__ import annotations

import threading
from datetime import datetime

from fastapi import APIRouter

router = APIRouter(prefix="/sync", tags=["sync"])

# Estado compartido de la última ejecución
_sync_state: dict = {
    "running": False,
    "source": None,       # "ml" | "tn" | "all"
    "last_run": None,
    "last_result": None,
    "last_error": None,
}


def _run_ml_background(year_from: int | None = None, month_from: int | None = None) -> None:
    _sync_state["running"] = True
    _sync_state["source"]  = "ml"
    _sync_state["last_error"] = None
    try:
        from app.services.ml_sync import run_full_sync
        result = run_full_sync(year_from, month_from)
        _sync_state["last_result"] = result
        _sync_state["last_run"]    = datetime.now().isoformat()
    except Exception as exc:
        _sync_state["last_error"] = str(exc)
        print(f"[sync/ml] Error: {exc}")
    finally:
        _sync_state["running"] = False


def _run_tn_background(year_from: int | None = None, month_from: int | None = None) -> None:
    _sync_state["running"] = True
    _sync_state["source"]  = "tn"
    _sync_state["last_error"] = None
    try:
        from app.services.tn_sync import run_full_tn_sync
        result = run_full_tn_sync(year_from, month_from)
        _sync_state["last_result"] = result
        _sync_state["last_run"]    = datetime.now().isoformat()
    except Exception as exc:
        _sync_state["last_error"] = str(exc)
        print(f"[sync/tn] Error: {exc}")
    finally:
        _sync_state["running"] = False


def _run_all_background(year_from: int | None = None, month_from: int | None = None) -> None:
    _sync_state["running"] = True
    _sync_state["source"]  = "all"
    _sync_state["last_error"] = None
    results: dict = {}
    try:
        from app.services.ml_sync import run_full_sync
        results["ml"] = run_full_sync(year_from, month_from)
    except Exception as exc:
        _sync_state["last_error"] = f"ML: {exc}"
        print(f"[sync/all] Error ML: {exc}")
    try:
        from app.services.tn_sync import run_full_tn_sync
        results["tn"] = run_full_tn_sync(year_from, month_from)
    except Exception as exc:
        prev = _sync_state.get("last_error") or ""
        _sync_state["last_error"] = (prev + f" | TN: {exc}").strip(" |")
        print(f"[sync/all] Error TN: {exc}")
    _sync_state["last_result"] = results
    _sync_state["last_run"]    = datetime.now().isoformat()
    _sync_state["running"]     = False


# ── endpoints ─────────────────────────────────────────────────────────────────

@router.post("/ml")
async def trigger_ml_sync(year_from: int | None = None, month_from: int | None = None):
    """
    Sync ML en segundo plano. Sin parámetros: SOLO el mes actual.
    Con year_from/month_from: desde ese mes hasta el actual (inclusive).
    """
    if _sync_state["running"]:
        return {"status": "already_running", "message": "Ya hay una sincronización en curso."}
    threading.Thread(target=_run_ml_background, args=(year_from, month_from), daemon=True).start()
    return {"status": "started", "source": "ml", "from": f"{year_from}-{month_from}" if year_from else "mes actual"}


@router.post("/tn")
async def trigger_tn_sync(year_from: int | None = None, month_from: int | None = None):
    """Sync TN en segundo plano. Sin parámetros: SOLO el mes actual."""
    if _sync_state["running"]:
        return {"status": "already_running", "message": "Ya hay una sincronización en curso."}
    threading.Thread(target=_run_tn_background, args=(year_from, month_from), daemon=True).start()
    return {"status": "started", "source": "tn", "from": f"{year_from}-{month_from}" if year_from else "mes actual"}


@router.post("/all")
async def trigger_all_sync(year_from: int | None = None, month_from: int | None = None):
    """Sync ML + TN en segundo plano. Sin parámetros: SOLO el mes actual."""
    if _sync_state["running"]:
        return {"status": "already_running", "message": "Ya hay una sincronización en curso."}
    threading.Thread(target=_run_all_background, args=(year_from, month_from), daemon=True).start()
    return {"status": "started", "source": "all", "from": f"{year_from}-{month_from}" if year_from else "mes actual"}


@router.get("/status")
async def sync_status():
    """Estado de la última sincronización."""
    return {
        "running":     _sync_state["running"],
        "source":      _sync_state["source"],
        "last_run":    _sync_state["last_run"],
        "last_result": _sync_state["last_result"],
        "last_error":  _sync_state["last_error"],
    }


@router.get("/debug-month")
async def debug_month(year: int, month: int):
    """
    Compara, para un mes, lo que dicen las órdenes reales de ML vs lo que tiene
    el dashboard. Detecta ítems sin mapear (cuyas ventas se descartan) y el
    desfasaje por envío (ML total_amount/paid vs facturación producto).
    """
    from fastapi.concurrency import run_in_threadpool
    return await run_in_threadpool(_debug_month_sync, year, month)


def _debug_month_sync(year: int, month: int) -> dict:
    from decimal import Decimal
    from sqlalchemy import select
    from app.services.ml_client import MLClient
    from app.database import SyncSessionLocal
    from app.models.sales import MonthlySales
    from app.models.product import Product

    client = MLClient()
    orders = client.get_orders_for_month(year, month)

    with SyncSessionLocal() as db:
        prods = db.execute(select(Product)).scalars().all()
        by_item = {p.ml_item_id: p.id for p in prods if p.ml_item_id}
        ms = db.execute(
            select(MonthlySales).where(MonthlySales.year == year, MonthlySales.month == month)
        ).scalars().all()
        dash_ml_rev = sum((Decimal(str(m.ml_revenue or 0)) for m in ms), Decimal("0"))
        dash_ml_units = sum((m.ml_units or 0) for m in ms)

    paid = [o for o in orders if o.get("status") == "paid"]
    prod_total = Decimal("0"); order_total = Decimal("0"); paid_total = Decimal("0"); units = 0
    unmapped: dict[str, Decimal] = {}
    for o in paid:
        order_total += Decimal(str(o.get("total_amount") or 0))
        paid_total += Decimal(str(o.get("paid_amount") or 0))
        for oi in o.get("order_items", []):
            iid = (oi.get("item") or {}).get("id", "")
            amt = Decimal(str(oi.get("unit_price") or 0)) * int(oi.get("quantity") or 0)
            prod_total += amt; units += int(oi.get("quantity") or 0)
            if iid not in by_item:
                unmapped[iid] = unmapped.get(iid, Decimal("0")) + amt

    return {
        "period": f"{year}-{month:02d}",
        "ml_orders_paid": len(paid),
        "ml_units": units,
        "ml_facturacion_producto": float(prod_total),     # precio*cant (como el dashboard)
        "ml_total_amount": float(order_total),             # total de la orden segun ML
        "ml_paid_amount": float(paid_total),               # lo que pago el comprador (incl envio)
        "dashboard_ml_revenue": float(dash_ml_rev),
        "dashboard_ml_units": dash_ml_units,
        "diff_producto_vs_dashboard": float(prod_total - dash_ml_rev),
        "diff_pagado_vs_producto_envio": float(paid_total - prod_total),
        "unmapped_items_count": len(unmapped),
        "unmapped_facturacion": float(sum(unmapped.values(), Decimal("0"))),
        "unmapped_top": sorted(([k, float(v)] for k, v in unmapped.items()), key=lambda x: -x[1])[:10],
    }


@router.post("/rebuild-ml-month")
async def rebuild_ml_month(year: int, month: int, dry_run: bool = False):
    """
    Reconstruye comisiones, envío e ingreso por envío de un mes desde la API de
    FACTURACIÓN de ML (/billing/integration): cargos REALES por venta, sin
    estimaciones. Mapeo de códigos (verificado contra el reporte del usuario):
      comisiones = CVFV (cargo por venta) + CVFF (costo fijo) + CVFN (cuotas)
                   + CFCB − bonificaciones (BVFV/BVFF/BVFN)
      envío      = CFF + CXD + CDSD (dif. medidas/peso) + CESM + CFWA
                   − bonificaciones (BFF/BXD/BDSD)
      ingreso_envio = por envío vía /shipments/{id}/costs: receiver.cost (lo
                   que pagó el comprador, acreditado al vendedor) + la
                   compensación Flex de senders[] (ML paga por entrega Flex;
                   NO está ni en la orden ni en los cargos de facturación).
    Impuestos y anulaciones NO se tocan (ya salen reales de MP/órdenes).
    Cargos excluidos (publicidad PADS, CGMV, percepciones) se devuelven aparte.
    Filtra por fecha de VENTA en el mes calendario (cubre los 2 períodos 15-14).
    """
    from fastapi.concurrency import run_in_threadpool
    return await run_in_threadpool(_rebuild_ml_month_sync, year, month, dry_run)


def _rebuild_ml_month_sync(year: int, month: int, dry_run: bool) -> dict:
    from decimal import Decimal
    from sqlalchemy import select
    from app.database import SyncSessionLocal
    from app.models.product import Product
    from app.models.sales import MonthlySales
    from app.services.ml_client import MLClient

    client = MLClient()
    ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
    period_keys = [f"{year:04d}-{month:02d}-01", f"{ny:04d}-{nm:02d}-01"]
    month_str = f"{year:04d}-{month:02d}"

    COMIS = {"CVFV", "CVFF", "CVFN", "CFCB"}
    COMIS_BON = {"BVFV", "BVFF", "BVFN"}
    ENVIO = {"CFF", "CXD", "CDSD", "CESM", "CFWA"}
    ENVIO_BON = {"BFF", "BXD", "BDSD"}

    per_item: dict[str, dict] = {}
    seen_ship: set[str] = set()
    ship_weights: dict[str, list] = {}
    excluded: dict[str, float] = {}
    rows_month = 0

    def item_rows(iid: str) -> dict:
        return per_item.setdefault(iid, {
            "comisiones": Decimal("0"), "envio": Decimal("0"), "ingreso_envio": Decimal("0"),
        })

    import time as _t
    for key in period_keys:
        offset = 0
        expected_total = None
        fetched = 0
        while True:
            # Robustez: reintentar la página hasta 4 veces (la API de ML
            # rate-limitea cuando el rebuild ya pegó muchas veces). NO escribir
            # con datos parciales — fue la causa de un abril a la mitad.
            data = None
            for attempt in range(4):
                try:
                    data = client.get(
                        f"/billing/integration/periods/key/{key}/group/ML/details",
                        {"document_type": "BILL", "limit": 1000, "offset": offset},
                    )
                    break
                except Exception as exc:
                    if attempt == 3:
                        return {"error": f"billing API {key} offset={offset}: {str(exc)[:120]}"}
                    _t.sleep(2 * (attempt + 1))
            if expected_total is None:
                expected_total = int(data.get("total") or 0)
            results = data.get("results") or []
            fetched += len(results)
            for r in results:
                ci = r.get("charge_info") or {}
                st = ci.get("detail_sub_type") or ""
                dt = ci.get("detail_type") or ""
                amt = Decimal(str(ci.get("detail_amount") or 0))
                si = r.get("sales_info") or []
                if not si:
                    continue  # agregados de cuenta (percepciones etc.) — no son por venta
                if (si[0].get("sale_date_time") or "")[:7] != month_str:
                    continue
                rows_month += 1
                items = r.get("items_info") or []
                weights = [
                    (i.get("item_id") or "?",
                     Decimal(str(i.get("item_price") or 0)) * int(i.get("item_amount") or 1))
                    for i in items
                ]
                total_w = sum((w for _, w in weights), Decimal("0")) or Decimal("1")

                bucket = sign = None
                if dt == "CHARGE" and st in COMIS: bucket, sign = "comisiones", 1
                elif dt == "BONUS" and st in COMIS_BON: bucket, sign = "comisiones", -1
                elif dt == "CHARGE" and st in ENVIO: bucket, sign = "envio", 1
                elif dt == "BONUS" and st in ENVIO_BON: bucket, sign = "envio", -1
                else:
                    excluded[f"{dt}/{st}"] = excluded.get(f"{dt}/{st}", 0.0) + float(amt)

                if bucket:
                    for iid, w in weights:
                        item_rows(iid)[bucket] += Decimal(sign) * amt * w / total_w

                # Registrar el envío (una vez) para consultar su costo/ingreso después
                sh = r.get("shipping_info") or {}
                ship_id = str(sh.get("shipping_id") or "")
                if ship_id and ship_id not in seen_ship:
                    seen_ship.add(ship_id)
                    ship_weights[ship_id] = weights

            if len(results) < 1000:
                break
            offset += 1000

        # Verificación de completitud: si la API dijo total=N y trajimos menos,
        # algo se cortó → abortar sin escribir (no corromper el mes).
        if expected_total and fetched < expected_total:
            return {"error": f"billing API {key} incompleto: {fetched}/{expected_total} "
                             f"filas — reintentá (rate-limit de ML). NO se escribió nada."}

    # Ingreso por envío REAL por envío: /shipments/{id}/costs →
    #   receiver.cost (pagado por el comprador, acreditado al vendedor)
    #   + senders[].compensation (crédito Flex por entrega)
    import time as _time
    ship_errors = 0
    income_receiver = Decimal("0")
    income_flex = Decimal("0")
    for sid, weights in ship_weights.items():
        try:
            costs = client.get(f"/shipments/{sid}/costs", None)
        except Exception:
            ship_errors += 1
            continue
        rec = Decimal(str((costs.get("receiver") or {}).get("cost") or 0))
        comp = sum(
            (Decimal(str(s.get("compensation") or 0)) for s in (costs.get("senders") or [])),
            Decimal("0"),
        )
        income = rec + comp
        income_receiver += rec
        income_flex += comp
        if income > 0:
            total_w = sum((w for _, w in weights), Decimal("0")) or Decimal("1")
            for iid, w in weights:
                item_rows(iid)["ingreso_envio"] += income * w / total_w
        _time.sleep(0.08)  # rate-limit ML

    tot = {k: float(sum(d[k] for d in per_item.values())) for k in ("comisiones", "envio", "ingreso_envio")}
    result = {
        "period": month_str, "charge_rows_del_mes": rows_month,
        "totales": {k: round(v, 2) for k, v in tot.items()},
        "envios_consultados": len(ship_weights), "envios_con_error": ship_errors,
        "ingreso_envio_comprador": round(float(income_receiver), 2),
        "ingreso_envio_flex": round(float(income_flex), 2),
        "cargos_excluidos": {k: round(v, 2) for k, v in sorted(excluded.items(), key=lambda x: -x[1])},
        "dry_run": dry_run,
    }
    if dry_run:
        return result

    with SyncSessionLocal() as db:
        prods = db.execute(select(Product)).scalars().all()
        by_item = {p.ml_item_id: p.id for p in prods if p.ml_item_id}
        per_prod: dict[int, dict] = {}
        unmapped: dict[str, float] = {}
        for iid, d in per_item.items():
            pid = by_item.get(iid)
            if not pid:
                unmapped[iid] = round(float(d["comisiones"]), 2)
                continue
            t = per_prod.setdefault(pid, {"comisiones": Decimal("0"), "envio": Decimal("0"), "ingreso_envio": Decimal("0")})
            for k in t: t[k] += d[k]

        # Cero­ar comisiones/envío/ingreso_envio de TODAS las filas del mes antes
        # de escribir: si un producto vendió pero el rebuild no le encontró
        # cargos, no debe quedar el valor viejo del método MP (dejaba residuos).
        all_rows = db.execute(select(MonthlySales).where(
            MonthlySales.year == year, MonthlySales.month == month)).scalars().all()
        for row in all_rows:
            row.comisiones = Decimal("0")
            row.envio = Decimal("0")
            row.ingreso_envio = Decimal("0")

        updated = 0
        for pid, t in per_prod.items():
            row = db.execute(select(MonthlySales).where(
                MonthlySales.product_id == pid,
                MonthlySales.year == year, MonthlySales.month == month,
            )).scalar_one_or_none()
            if not row:
                continue
            row.comisiones = t["comisiones"].quantize(Decimal("0.01"))
            row.envio = t["envio"].quantize(Decimal("0.01"))
            row.ingreso_envio = t["ingreso_envio"].quantize(Decimal("0.01"))
            updated += 1
        # Marcar el mes como PROTEGIDO: la sync semanal de ML ya no puede pisar
        # comisiones/envío/ingreso_envio de este mes (proceso estándar).
        from app.services.ml_sync import add_protected_month
        add_protected_month(db, month_str)
        db.commit()
        result["products_updated"] = updated
        result["items_sin_mapear"] = unmapped
        result["mes_protegido"] = True
    return result


@router.post("/load-month-financials")
async def load_month_financials(
    year: int,
    month: int,
    costo_venta: float | None = None,
    gastos: float | None = None,
    ingreso_envio: float | None = None,
):
    """
    Carga TOTALES de mes que el usuario saca de sus reportes reales, prorrateados
    entre los productos del mes (total EXACTO; residual al de mayor peso):
      - costo_venta / gastos → prorrateo por facturación total.
      - ingreso_envio → prorrateo por facturación ML ("Ingresos por envío" del
        reporte de facturación de ML; los créditos de Flex NO están en la API de
        órdenes, solo en ese reporte — la sync captura apenas el envío que paga
        el comprador dentro del pago).
    Solo toca los campos provistos. Pensado para meses cerrados. Requiere auth.
    OJO: si se re-sincroniza el mes vía /sync/ml, ingreso_envio se pisa con el
    valor de órdenes (menor) → recargar.
    """
    from fastapi.concurrency import run_in_threadpool
    return await run_in_threadpool(_load_month_financials_sync, year, month,
                                   costo_venta, gastos, ingreso_envio)


def _load_month_financials_sync(year: int, month: int,
                                costo_venta: float | None, gastos: float | None,
                                ingreso_envio: float | None = None) -> dict:
    from decimal import ROUND_HALF_UP, Decimal
    from sqlalchemy import select
    from app.database import SyncSessionLocal
    from app.models.sales import MonthlySales

    _CENT = Decimal("0.01")
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(MonthlySales).where(MonthlySales.year == year, MonthlySales.month == month)
        ).scalars().all()
        if not rows:
            return {"error": f"sin filas en monthly_sales para {year}-{month:02d}"}

        ordered = sorted(rows, key=lambda r: Decimal(str(r.facturacion or 0)), reverse=True)
        total_fact = sum((Decimal(str(r.facturacion or 0)) for r in ordered), Decimal("0"))
        n = len(ordered)

        def distribute(total_raw, attr, weight_attr: str = "facturacion") -> float:
            total = abs(Decimal(str(total_raw))).quantize(_CENT)
            total_w = sum((Decimal(str(getattr(r, weight_attr) or 0)) for r in ordered), Decimal("0"))
            assigned = Decimal("0")
            top = max(ordered, key=lambda r: Decimal(str(getattr(r, weight_attr) or 0)))
            for r in ordered:
                w = Decimal(str(getattr(r, weight_attr) or 0))
                if total_w > 0:
                    share = (total * w / total_w).quantize(_CENT, ROUND_HALF_UP)
                else:
                    share = (total / n).quantize(_CENT, ROUND_HALF_UP)
                setattr(r, attr, share)
                assigned += share
            resid = (total - assigned).quantize(_CENT)
            if resid != 0:
                cur = Decimal(str(getattr(top, attr) or 0))
                setattr(top, attr, (cur + resid).quantize(_CENT))
            return float(total)

        result = {"period": f"{year}-{month:02d}", "rows": n, "total_facturacion": float(total_fact)}
        if costo_venta is not None:
            result["costo_venta_total"] = distribute(costo_venta, "costo_venta")
        if gastos is not None:
            result["gastos_total"] = distribute(gastos, "gastos")
        if ingreso_envio is not None:
            # prorrateo por facturación ML (el envío es de MercadoLibre)
            result["ingreso_envio_total"] = distribute(ingreso_envio, "ingreso_envio", "ml_revenue")
        db.commit()
        return result


@router.post("/backfill-tn-fees")
async def backfill_tn_fees(year: int, month: int, body: dict):
    """
    Carga las comisiones del gateway de TiendaNube (tn_fees) para un mes, con los
    fees REALES del CSV de movimientos de Pago Nube.

    body = {"fees_by_order": {"576": 1547.43, ...}}  (número de venta TN → fee).
    Las órdenes del mes que no estén en el mapa (gateway Mercado Pago) se
    resuelven vía MP /v1/payments (fees reales) o % fallback.
    Escribe monthly_sales.tn_fees por producto (sobrescribe el mes). No toca
    facturación/comisiones ML/etc.
    """
    from fastapi.concurrency import run_in_threadpool
    fees_raw = (body or {}).get("fees_by_order") or {}
    return await run_in_threadpool(_backfill_tn_fees_sync, year, month, fees_raw)


def _backfill_tn_fees_sync(year: int, month: int, fees_raw: dict) -> dict:
    from decimal import Decimal
    from sqlalchemy import select
    from app.database import SyncSessionLocal
    from app.models.product import Product
    from app.models.sales import MonthlySales
    from app.services.ml_client import MLClient
    from app.services.tn_client import TNClient
    from app.services.tn_sync import _agg_order_fees

    fees_by_order = {str(k): Decimal(str(v)) for k, v in fees_raw.items()}
    client = TNClient()
    orders = client.get_orders_for_month(year, month)
    try:
        mlc = MLClient()
    except Exception:
        mlc = None
    fee_by_tnpid = _agg_order_fees(orders, fees_by_order, mlc)

    with SyncSessionLocal() as db:
        # tn_product_id (+ extra_tn_ids) → product.id
        tn_to_prod: dict[int, int] = {}
        for p in db.execute(select(Product)).scalars().all():
            if p.tn_product_id:
                try: tn_to_prod[int(p.tn_product_id)] = p.id
                except ValueError: pass
            for extra in (p.extra_tn_ids or "").split(","):
                extra = extra.strip()
                if extra:
                    try: tn_to_prod[int(extra)] = p.id
                    except ValueError: pass

        per_product: dict[int, Decimal] = {}
        unmapped: dict[int, float] = {}
        for tn_pid, fee in fee_by_tnpid.items():
            prod_id = tn_to_prod.get(tn_pid)
            if prod_id:
                per_product[prod_id] = per_product.get(prod_id, Decimal("0")) + fee
            else:
                unmapped[tn_pid] = float(fee)

        updated = 0
        no_row = []
        for prod_id, fee in per_product.items():
            row = db.execute(select(MonthlySales).where(
                MonthlySales.product_id == prod_id,
                MonthlySales.year == year, MonthlySales.month == month,
            )).scalar_one_or_none()
            if not row:
                no_row.append(prod_id)
                continue
            row.tn_fees = fee.quantize(Decimal("0.01"))
            updated += 1
        db.commit()

    return {
        "period": f"{year}-{month:02d}",
        "tn_orders": len(orders),
        "fees_from_csv": len(fees_by_order),
        "total_fees_applied": float(sum(per_product.values(), Decimal("0"))),
        "products_updated": updated,
        "products_sin_fila_mensual": no_row,
        "tn_products_sin_mapear": unmapped,
    }


@router.get("/debug-billing")
async def debug_billing():
    """Inspecciona un pago via MP /v1/payments para ver fee_details y taxes_amount."""
    import urllib.request as _req
    import urllib.parse as _parse
    import json as _json
    from app.services.ml_client import MLClient
    from app.api.v1.auth_ml import get_ml_token_from_db

    client = MLClient()
    token  = get_ml_token_from_db() or client._token
    MP     = "https://api.mercadopago.com"

    def _get(url):
        r = _req.Request(url, headers={"Authorization": f"Bearer {token}"})
        resp = _req.urlopen(r, timeout=15)
        return _json.loads(resp.read().decode())

    # 1. Buscar un pago reciente via MP
    url = MP + "/v1/payments/search?" + _parse.urlencode({
        "collector.id": client.seller_id,
        "status":       "approved",
        "limit":        5,
    })
    search = _get(url)
    payments = search.get("results", [])
    if not payments:
        return {"error": "No se encontraron pagos"}

    # 2. Buscar uno con taxes_amount > 0 o tomar el primero
    pay = next((p for p in payments if p.get("taxes_amount", 0) > 0), payments[0])

    # 3. Traer el detalle completo del pago
    detail = _get(f"{MP}/v1/payments/{pay['id']}")

    return {
        "payment_id":        detail.get("id"),
        "transaction_amount": detail.get("transaction_amount"),
        "net_received_amount": detail.get("transaction_details", {}).get("net_received_amount"),
        "taxes_amount":       detail.get("taxes_amount"),
        "fee_details":        detail.get("fee_details"),
        "taxes":              detail.get("taxes"),
        "charges_details":    detail.get("charges_details"),
        "all_keys":           list(detail.keys()),
    }


@router.get("/debug-collection")
async def debug_collection():
    """
    Diagnóstico: compara /collections, /v1/payments y /orders/{id}
    para encontrar dónde ML expone el desglose de impuestos (IIBB).
    """
    import calendar
    from datetime import date
    from app.services.ml_client import MLClient

    client = MLClient()
    today  = date.today()
    last_day = calendar.monthrange(today.year, today.month)[1]
    date_from = f"{today.year}-{today.month:02d}-01T00:00:00.000-03:00"
    date_to   = f"{today.year}-{today.month:02d}-{last_day:02d}T23:59:59.000-03:00"

    data = client.get("/orders/search", {
        "seller":                  client.seller_id,
        "order.date_closed.from":  date_from,
        "order.date_closed.to":    date_to,
        "order.status":            "paid",
        "limit":                   20,
        "offset":                  0,
    })
    orders = data.get("results", [])
    if not orders:
        return {"error": "No hay ordenes este mes"}

    # Preferir una orden de pago único (1 cuota) para ver taxes bien
    order = next(
        (o for o in orders if any(
            p.get("installments", 0) == 1
            for p in o.get("payments", [])
            if p.get("status") == "approved"
        )),
        orders[0]
    )
    # También guardar el taxes directo del search result
    search_taxes = order.get("taxes")
    pay_id  = None
    for pay in order.get("payments", []):
        if pay.get("status") == "approved":
            pay_id = pay["id"]
            break

    result = {
        "order_id":          order.get("id"),
        "total_amount":      order.get("total_amount"),
        "taxes_in_search":   search_taxes,   # taxes directo del /orders/search
        "installments":      next((p.get("installments") for p in order.get("payments",[]) if p.get("status")=="approved"), None),
        "order_items_sale_fee": [
            {"item": oi.get("item",{}).get("id"), "sale_fee": oi.get("sale_fee")}
            for oi in order.get("order_items", [])
        ],
    }

    if pay_id:
        # 1. /collections/{id}  — el que usamos actualmente
        result["collections"] = client.get_collection(pay_id)

        # 2. /v1/payments/{id}  — endpoint de Mercado Pago con fee_details
        try:
            result["mp_payment"] = client.get(f"/v1/payments/{pay_id}")
        except Exception as e:
            result["mp_payment_error"] = str(e)

        # 3. Orden completa via /orders/{id} — puede tener campos extra
        try:
            result["full_order"] = client.get(f"/orders/{order['id']}")
        except Exception as e:
            result["full_order_error"] = str(e)

    return result
