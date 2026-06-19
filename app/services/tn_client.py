"""
Cliente HTTP para la API de TiendaNube.

Documentación: https://dev.tiendanube.com/docs/developer-tools/nuvemshop-api
Auth header: "Authentication: bearer {access_token}"
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from app.config import get_settings

USER_AGENT = "Valsho Dashboard (valsho.com.ar)"


_EMPTY_HEADERS: dict = {}


def _tn_request(url: str, token: str) -> tuple[Any, Any]:
    """
    Realiza un GET a la API de TN.
    Devuelve (body_parsed, response_headers).
    Si TN devuelve 404 con "Last page is 0" (mes sin órdenes), devuelve ([], {}).
    """
    req = urllib.request.Request(
        url,
        headers={
            "Authentication": f"bearer {token}",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        # TN devuelve 404 cuando no hay resultados ("Last page is 0")
        if e.code == 404 and "Last page is 0" in raw:
            return [], _EMPTY_HEADERS
        print(f"[tn_client] HTTP {e.code} en {url} — {raw[:300]}")
        raise
    body = json.loads(resp.read().decode())
    return body, resp.headers


class TNClient:
    """
    Cliente para TiendaNube. Lee el token del .env en cada instancia.
    """

    def __init__(self) -> None:
        s = get_settings()
        # Priorizar token/store guardados en DB (actualizados via /auth/tn/callback)
        try:
            from app.api.v1.auth_tn import get_tn_token_from_db
            db_token = get_tn_token_from_db("tn_access_token")
            db_store = get_tn_token_from_db("tn_store_id")
        except Exception:
            db_token = db_store = None
        self._token    = (db_token or s.tn_access_token or "").strip()
        self._store_id = (db_store or s.tn_store_id or "").strip()
        self.base_url  = f"{s.tn_base_url}/{self._store_id}"

    # ── request helper ────────────────────────────────────────────────────────

    def get(self, path: str, params: dict | None = None) -> tuple[Any, Any]:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return _tn_request(url, self._token)

    def get_order(self, order_id) -> dict | None:
        """Trae una orden completa por id (los webhooks de TN solo mandan el id)."""
        try:
            data, _ = self.get(f"/orders/{order_id}")
            return data
        except Exception:
            return None

    # ── productos ─────────────────────────────────────────────────────────────

    def get_all_products(self) -> list[dict]:
        """Devuelve todos los productos publicados en la tienda."""
        products: list[dict] = []
        page = 1
        while True:
            data, headers = self.get("/products", {"per_page": 200, "page": page})
            if not data:
                break
            products.extend(data)
            total = int(headers.get("x-total-count") or headers.get("X-Total-Count") or len(products))
            if len(products) >= total:
                break
            page += 1
            time.sleep(0.2)
        return products

    # ── órdenes ───────────────────────────────────────────────────────────────

    def list_webhooks(self) -> list[dict]:
        """Lista los webhooks registrados en la tienda."""
        data, _ = self.get("/webhooks")
        return data if isinstance(data, list) else []

    def register_webhook(self, event: str, url: str) -> dict:
        """Registra un nuevo webhook en TN. Devuelve el webhook creado."""
        import json as _json
        payload = _json.dumps({"event": event, "url": url}).encode()
        req = urllib.request.Request(
            self.base_url + "/webhooks",
            data=payload,
            headers={
                "Authentication": f"bearer {self._token}",
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        resp = urllib.request.urlopen(req, timeout=30)
        return _json.loads(resp.read().decode())

    def delete_webhook(self, webhook_id: int) -> None:
        """Elimina un webhook por ID."""
        req = urllib.request.Request(
            self.base_url + f"/webhooks/{webhook_id}",
            headers={
                "Authentication": f"bearer {self._token}",
                "User-Agent": USER_AGENT,
            },
            method="DELETE",
        )
        urllib.request.urlopen(req, timeout=30)

    def get_orders_for_month(self, year: int, month: int) -> list[dict]:
        """
        Trae todas las órdenes con payment_status=paid del mes dado.
        Pagina automáticamente.
        """
        import calendar
        last_day  = calendar.monthrange(year, month)[1]
        # ISO 8601 con timezone -03:00 (con dos puntos, requerido por TN)
        date_from = f"{year}-{month:02d}-01T00:00:00-03:00"
        date_to   = f"{year}-{month:02d}-{last_day:02d}T23:59:59-03:00"

        # Incluimos paid (transferencia) + authorized (MercadoPago en TN)
        # Excluimos pending (sin pagar), voided y refunded
        VALID_PAYMENT = {"paid", "authorized"}

        raw: list[dict] = []
        page = 1
        while True:
            data, headers = self.get("/orders", {
                "per_page":       200,
                "page":           page,
                "created_at_min": date_from,
                "created_at_max": date_to,
            })
            if not data:
                break
            raw.extend(data)
            total = int(headers.get("x-total-count") or headers.get("X-Total-Count") or len(raw))
            if len(raw) >= total:
                break
            page += 1
            time.sleep(0.2)

        orders = [
            o for o in raw
            if o.get("status") != "cancelled"
            and o.get("payment_status") in VALID_PAYMENT
        ]
        return orders
