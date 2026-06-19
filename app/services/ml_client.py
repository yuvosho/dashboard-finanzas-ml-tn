"""
Cliente HTTP para la API de MercadoLibre.
Maneja autenticación, refresco de token y reintentos básicos.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from app.config import get_settings

# Ruta del .env para actualizar tokens en disco
ENV_PATH = Path(__file__).parent.parent.parent / ".env"


def _update_env(key: str, value: str) -> None:
    """Reemplaza el valor de una clave en el archivo .env."""
    text = ENV_PATH.read_text(encoding="utf-8")
    lines = []
    found = False
    for line in text.splitlines():
        if line.startswith(f"{key}="):
            lines.append(f"{key}={value}")
            found = True
        else:
            lines.append(line)
    if not found:
        lines.append(f"{key}={value}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _http_post(url: str, data: dict) -> dict:
    payload = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=payload, method="POST")
    resp = urllib.request.urlopen(req, timeout=30)
    return json.loads(resp.read().decode())


def _http_get(url: str, token: str) -> dict:
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {token}"}
    )
    resp = urllib.request.urlopen(req, timeout=30)
    return json.loads(resp.read().decode())


class MLClient:
    """
    Cliente stateless para ML. Lee el token del .env en cada instancia.
    Si el token está vencido intenta refrescarlo automáticamente.
    """

    AUTH_URL = "https://auth.mercadolibre.com.ar/authorization"
    TOKEN_URL = "https://api.mercadolibre.com/oauth/token"

    def __init__(self) -> None:
        s = get_settings()
        self.base_url   = s.ml_base_url
        self.seller_id  = s.ml_seller_id
        self._client_id = s.ml_client_id
        self._secret    = s.ml_client_secret
        self._redirect  = s.ml_redirect_uri
        self._refresh   = s.ml_refresh_token

        # Priorizar tokens guardados en DB (actualizados via /auth/ml/callback)
        from app.api.v1.auth_ml import get_ml_token_from_db
        db_token   = get_ml_token_from_db()
        db_refresh = get_ml_token_from_db("ml_refresh_token")
        self._token   = (db_token   or s.ml_access_token).strip()
        self._refresh = (db_refresh or s.ml_refresh_token or "").strip()

    # ── token ──────────────────────────────────────────────────────────────

    def refresh_token(self) -> bool:
        """Refresca el access_token usando el refresh_token. Devuelve True si ok."""
        if not self._refresh:
            return False
        try:
            data = _http_post(self.TOKEN_URL, {
                "grant_type":    "refresh_token",
                "client_id":     self._client_id,
                "client_secret": self._secret,
                "refresh_token": self._refresh,
            })
            self._token   = data["access_token"]
            self._refresh = data.get("refresh_token", self._refresh)
            # Persistir en DB (fuente de verdad en producción)
            from app.api.v1.auth_ml import save_ml_token
            save_ml_token(self._token, self._refresh)
            # También actualizar .env local como fallback
            _update_env("ML_ACCESS_TOKEN", self._token)
            _update_env("ML_REFRESH_TOKEN", self._refresh)
            get_settings.cache_clear()
            print(f"[ML] Token refrescado OK.")
            return True
        except Exception as exc:
            print(f"[ML] Error refrescando token: {exc}")
            return False

    # ── requests ───────────────────────────────────────────────────────────

    def get(self, path: str, params: dict | None = None) -> dict:
        """GET con reintento automático si el token expiró (401)."""
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            return _http_get(url, self._token)
        except urllib.error.HTTPError as e:
            if e.code == 401 and self.refresh_token():
                return _http_get(url, self._token)
            raise

    def get_collection(self, payment_id: int | str) -> dict:
        """Trae el detalle de un cobro (collection) por payment_id."""
        try:
            return self.get(f"/collections/{payment_id}")
        except Exception:
            return {}

    def get_mp_payment(self, payment_id: int | str) -> dict:
        """
        Trae el detalle completo del pago via Mercado Pago API.
        Incluye charges_details con desglose exacto de:
          type='fee'      → comisiones ML (porcentaje + cuotas + fijo)
          type='tax'      → impuestos (IIBB por provincia)
          type='shipping' → envío cobrado al vendedor
        """
        try:
            url = f"https://api.mercadopago.com/v1/payments/{payment_id}"
            return _http_get(url, self._token)
        except Exception:
            return {}

    # ── helpers de negocio ─────────────────────────────────────────────────

    def get_all_item_ids(self) -> list[str]:
        """Devuelve todos los IDs de publicaciones del vendedor."""
        ids: list[str] = []
        offset = 0
        while True:
            data = self.get(
                f"/users/{self.seller_id}/items/search",
                {"limit": 100, "offset": offset},
            )
            batch = data.get("results", [])
            ids.extend(batch)
            if len(ids) >= data["paging"]["total"]:
                break
            offset += len(batch)
        return ids

    def get_items_details(self, item_ids: list[str]) -> list[dict]:
        """Trae título, SKU y estado de una lista de IDs (batch de 20)."""
        items = []
        for i in range(0, len(item_ids), 20):
            batch = item_ids[i : i + 20]
            url = (
                self.base_url
                + "/items?ids="
                + ",".join(batch)
                + "&attributes=id,title,seller_sku,status,category_id"
            )
            data = _http_get(url, self._token)
            for entry in data:
                if entry.get("code") == 200:
                    items.append(entry["body"])
        return items

    def get_item_inventory_ids(self, item_id: str) -> list[str]:
        """Devuelve los inventory_id (Full) de una publicación (item + variaciones)."""
        url = f"{self.base_url}/items/{item_id}?attributes=id,inventory_id,variations"
        b = _http_get(url, self._token)
        inv = []
        if b.get("inventory_id"):
            inv.append(b["inventory_id"])
        for v in b.get("variations") or []:
            if v.get("inventory_id"):
                inv.append(v["inventory_id"])
        return inv

    def get_inbound_received_since(self, inventory_id: str, since_iso: str) -> int:
        """
        Suma las unidades que INGRESARON a Full para un inventory_id desde
        `since_iso` (ISO 8601 UTC). Cuenta INBOUND_RECEPTION **y ADJUSTMENT
        positivos**: ML registra parte de una recepción como ADJUSTMENT cuando
        recuenta unidades en una segunda pasada (caso real: envío de 540 al Full
        entró como 509 de recepción + 32 de ajustes; solo contar recepciones
        dejaba la transferencia 'en tránsito' para siempre). El llamador acota
        con min(recibido, enviado), así un ajuste positivo ajeno no sobrecierra.

        Filtra por `type` del lado de ML (en MAYÚSCULAS — en minúsculas devuelve
        vacío) y por fecha del lado nuestro (date_from en la API no funciona).
        Resultados ordenados date_created desc → se corta al pasar `since`.
        """
        from datetime import datetime
        try:
            since_dt = datetime.fromisoformat(since_iso.replace("Z", "+00:00"))
        except Exception:
            since_dt = None

        total = 0
        for op_type in ("INBOUND_RECEPTION", "ADJUSTMENT"):
            data = self.get(
                "/stock/fulfillment/operations/search",
                {"inventory_id": inventory_id, "seller_id": self.seller_id,
                 "type": op_type, "limit": 200},
            )
            for op in data.get("results", []):
                if since_dt is not None:
                    try:
                        op_dt = datetime.fromisoformat((op.get("date_created") or "").replace("Z", "+00:00"))
                        if op_dt < since_dt:
                            break  # orden desc: lo que sigue es más viejo aún
                    except Exception:
                        pass
                qty = (op.get("detail") or {}).get("available_quantity") or 0
                if qty > 0:
                    total += int(qty)
        return total

    def debug_fulfillment(self) -> list[dict]:
        """
        Diagnóstico: por cada publicación, muestra logistic_type, available_quantity
        del item, inventory_id(s) y el stock REAL en Full consultando
        /inventories/{inventory_id}/stock/fulfillment.
        """
        ids = self.get_all_item_ids()
        out: list[dict] = []
        attrs = "id,available_quantity,inventory_id,variations,shipping,seller_custom_field,attributes,status"
        for i in range(0, len(ids), 20):
            batch = ids[i:i + 20]
            url = f"{self.base_url}/items?ids={','.join(batch)}&attributes={attrs}"
            data = _http_get(url, self._token)
            for entry in data:
                if entry.get("code") != 200:
                    continue
                b = entry.get("body") or {}
                shipping = b.get("shipping") or {}
                sku = (b.get("seller_custom_field") or "").strip()
                if not sku:
                    for a in b.get("attributes") or []:
                        if a.get("id") == "SELLER_SKU":
                            sku = (a.get("value_name") or "").strip()
                            break
                inv_ids = []
                if b.get("inventory_id"):
                    inv_ids.append(b["inventory_id"])
                for v in b.get("variations") or []:
                    if v.get("inventory_id"):
                        inv_ids.append(v["inventory_id"])
                full = {}
                for inv in inv_ids:
                    try:
                        fs = self.get(f"/inventories/{inv}/stock/fulfillment")
                        full[inv] = {"available": fs.get("available_quantity"), "total": fs.get("total")}
                    except Exception as e:
                        full[inv] = {"error": str(e)[:100]}
                out.append({
                    "item_id": b.get("id"),
                    "sku": sku.upper() if sku else None,
                    "logistic_type": shipping.get("logistic_type"),
                    "item_available_quantity": b.get("available_quantity"),
                    "inventory_ids": inv_ids,
                    "full_stock": full,
                })
                time.sleep(0.1)
        return out

    def get_fulfillment_stock(self) -> list[dict]:
        """
        Devuelve el stock REAL en Full por publicación, consultando el inventario
        de fulfillment de ML (no el available_quantity del item, que puede incluir
        stock del depósito propio).
        [{item_id, sku, available_quantity}, ...] — available_quantity = unidades en Full.
        """
        ids = self.get_all_item_ids()
        out: list[dict] = []
        attrs = "id,inventory_id,variations,seller_custom_field,attributes,status"
        for i in range(0, len(ids), 20):
            batch = ids[i:i + 20]
            url = f"{self.base_url}/items?ids={','.join(batch)}&attributes={attrs}"
            data = _http_get(url, self._token)
            for entry in data:
                if entry.get("code") != 200:
                    continue
                b = entry.get("body") or {}
                sku = (b.get("seller_custom_field") or "").strip()
                if not sku:
                    for a in b.get("attributes") or []:
                        if a.get("id") == "SELLER_SKU":
                            sku = (a.get("value_name") or "").strip()
                            break
                inv_ids = []
                if b.get("inventory_id"):
                    inv_ids.append(b["inventory_id"])
                for v in b.get("variations") or []:
                    if v.get("inventory_id"):
                        inv_ids.append(v["inventory_id"])
                full_qty = 0
                has_full = False
                for inv in inv_ids:
                    try:
                        fs = self.get(f"/inventories/{inv}/stock/fulfillment")
                        full_qty += int(fs.get("available_quantity") or 0)
                        has_full = True
                    except Exception:
                        pass
                # Solo devolvemos items que realmente tienen inventario en Full
                if has_full:
                    out.append({
                        "item_id": b.get("id"),
                        "sku": sku.upper() if sku else None,
                        "available_quantity": full_qty,
                    })
                time.sleep(0.1)
        return out

    def _get_fulfillment_stock_legacy(self) -> list[dict]:
        """[OBSOLETO] Usaba available_quantity del item — incorrecto."""
        ids = self.get_all_item_ids()
        result: list[dict] = []
        attrs = "id,available_quantity,seller_custom_field,attributes,shipping,status"
        for i in range(0, len(ids), 20):
            batch = ids[i : i + 20]
            url = (
                self.base_url
                + "/items?ids="
                + ",".join(batch)
                + f"&attributes={attrs}"
            )
            data = _http_get(url, self._token)
            for entry in data:
                if entry.get("code") != 200:
                    continue
                b = entry.get("body") or {}
                shipping = b.get("shipping") or {}
                if (shipping.get("logistic_type") or "").lower() != "fulfillment":
                    continue
                # SKU desde seller_custom_field o atributo SELLER_SKU
                sku = (b.get("seller_custom_field") or "").strip()
                if not sku:
                    for a in b.get("attributes") or []:
                        if a.get("id") == "SELLER_SKU":
                            sku = (a.get("value_name") or "").strip()
                            break
                result.append({
                    "item_id": b.get("id"),
                    "sku": sku.upper() if sku else None,
                    "available_quantity": int(b.get("available_quantity") or 0),
                })
            time.sleep(0.15)
        return result

    def get_recent_orders(self, since_iso: str) -> list[dict]:
        """
        Trae órdenes pagadas desde `since_iso` (formato ISO 8601).
        Usado por el poller de stock para detectar ventas nuevas.
        """
        orders: list[dict] = []
        offset = 0
        while True:
            data = self.get(
                "/orders/search",
                {
                    "seller": self.seller_id,
                    "order.date_closed.from": since_iso,
                    "order.status": "paid",
                    "limit": 50,
                    "offset": offset,
                },
            )
            batch = data.get("results", [])
            orders.extend(batch)
            total = data.get("paging", {}).get("total", 0)
            if len(orders) >= total:
                break
            offset += len(batch)
            time.sleep(0.15)
        return orders

    def get_logistic_type(self, shipping_id) -> str | None:
        """
        logistic_type del envío: 'fulfillment' (Full, ML despacha) vs
        'self_service'/'cross_docking'/'drop_off'/'xd_drop_off' (sale del depósito
        del vendedor). Devuelve None si no se puede determinar.
        """
        if not shipping_id:
            return None
        try:
            sh = self.get(f"/shipments/{shipping_id}", None)
            return sh.get("logistic_type")
        except Exception:
            return None

    def get_orders_for_month(self, year: int, month: int) -> list[dict]:
        """
        Trae TODAS las órdenes (paid + cancelled) de un mes dado.
        Pagina automáticamente de a 50.
        """
        import calendar
        last_day = calendar.monthrange(year, month)[1]
        date_from = f"{year}-{month:02d}-01T00:00:00.000-03:00"
        date_to   = f"{year}-{month:02d}-{last_day:02d}T23:59:59.000-03:00"

        orders: list[dict] = []
        offset = 0
        while True:
            data = self.get(
                "/orders/search",
                {
                    "seller":                   self.seller_id,
                    "order.date_closed.from":   date_from,
                    "order.date_closed.to":     date_to,
                    "order.status":             "paid",
                    "limit":                    50,
                    "offset":                   offset,
                },
            )
            batch = data.get("results", [])
            orders.extend(batch)
            total = data["paging"]["total"]
            if len(orders) >= total:
                break
            offset += len(batch)
            time.sleep(0.2)  # rate-limit amigable

        # También traemos las canceladas para calcular anulaciones
        offset = 0
        while True:
            data = self.get(
                "/orders/search",
                {
                    "seller":                   self.seller_id,
                    "order.date_created.from":  date_from,
                    "order.date_created.to":    date_to,
                    "order.status":             "cancelled",
                    "limit":                    50,
                    "offset":                   offset,
                },
            )
            batch = data.get("results", [])
            orders.extend(batch)
            total = data["paging"]["total"]
            if len(orders) >= total:
                break
            offset += len(batch)
            time.sleep(0.2)

        return orders
