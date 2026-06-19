from datetime import date

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import or_, select
from app.api.deps import get_db
from app.models.sales import MonthlySales
from app.models.product import Product, Category

router = APIRouter(prefix="/sales", tags=["sales"])

MESES_ES = {
    1: "Ene", 2: "Feb", 3: "Mar", 4: "Abr",
    5: "May", 6: "Jun", 7: "Jul", 8: "Ago",
    9: "Sep", 10: "Oct", 11: "Nov", 12: "Dic",
}


@router.get("/dashboard")
async def dashboard_data(db: AsyncSession = Depends(get_db)):
    """
    Devuelve todos los productos con sus datos mensuales.
    Estructura:
      {
        meses_labels: ["Jul 2025", ...],          # eje de tiempo común
        products: [                                 # un objeto por producto
          { id, sku, name, ml_item_id, active,
            category_id, category_name,
            meses: [ { label, year, month, unidades, facturacion, ... } ]
          }
        ]
      }
    """
    # Productos a mostrar: los ACTIVOS + los que tienen ventas históricas aunque
    # estén inactivos. Si filtráramos solo activos, la facturación de productos
    # pausados/discontinuados (que igual vendieron) desaparecería del dashboard
    # y no cuadraría con las métricas reales de ML.
    sold_ids = select(MonthlySales.product_id).distinct()
    prod_result = await db.execute(
        select(Product)
        .where(or_(Product.active == True, Product.id.in_(sold_ids)))  # noqa: E712
        .order_by(Product.name)
    )
    products = prod_result.scalars().all()

    if not products:
        return {"meses_labels": [], "products": []}

    prod_ids = [p.id for p in products]

    sales_result = await db.execute(
        select(MonthlySales)
        .where(MonthlySales.product_id.in_(prod_ids))
        .order_by(MonthlySales.year, MonthlySales.month)
    )
    all_sales = sales_result.scalars().all()

    # Eje de tiempo CONTINUO: desde el primer mes con datos hasta el MES ACTUAL,
    # inclusive, sin huecos. Garantiza que el mes nuevo aparezca el día 1 aunque
    # todavía no tenga ninguna venta (se muestra en cero hasta que llegan datos).
    today = date.today()
    current = (today.year, today.month)
    if all_sales:
        earliest = min((s.year, s.month) for s in all_sales)
    else:
        earliest = current
    periods = []
    y, m = earliest
    while (y, m) <= current:
        periods.append((y, m))
        m += 1
        if m > 12:
            m, y = 1, y + 1

    meses_labels = [f"{MESES_ES[m]} {y}" for y, m in periods]

    # Índice de ventas por (product_id, year, month)
    sales_index: dict[tuple[int, int, int], MonthlySales] = {}
    for s in all_sales:
        sales_index[(s.product_id, s.year, s.month)] = s

    # Traer categorías para enriquecer la respuesta
    cat_result = await db.execute(select(Category))
    cat_map = {c.id: c.name for c in cat_result.scalars().all()}

    output_products = []
    for prod in products:
        meses_data = []
        for year, month in periods:
            s = sales_index.get((prod.id, year, month))
            if s:
                tn_fees = getattr(s, "tn_fees", None) or 0
                costo_tn = getattr(s, "costo_venta_tn", None) or 0
                ing_envio = getattr(s, "ingreso_envio", None) or 0
                costo_total = float(s.costo_venta) + float(costo_tn)  # ML/FIFO + TN
                ingreso_neto  = float(s.facturacion + ing_envio - s.impuestos - s.envio
                                      - s.anulaciones - s.comisiones - tn_fees)
                utilidad_neta = ingreso_neto - costo_total - float(s.gastos)
                ml_pct = round(s.ml_units / s.unidades * 100, 1) if s.unidades > 0 else 100.0
                tn_pct = round(s.tn_units / s.unidades * 100, 1) if s.unidades > 0 else 0.0
                meses_data.append({
                    "label":       f"{MESES_ES[month]} {year}",
                    "year":        year,
                    "month":       month,
                    "unidades":    s.unidades,
                    "ml_units":    s.ml_units,
                    "tn_units":    s.tn_units,
                    "ml_pct":      ml_pct,
                    "tn_pct":      tn_pct,
                    "facturacion": float(s.facturacion),
                    "ml_revenue":  float(s.ml_revenue),
                    "tn_revenue":  float(s.tn_revenue),
                    "impuestos":   float(s.impuestos),
                    "envio":       float(s.envio),
                    "anulaciones": float(s.anulaciones),
                    "comisiones":  float(s.comisiones) + float(tn_fees),  # ML + gateway TN
                    "tn_fees":     float(tn_fees),
                    "ingreso_envio": float(ing_envio),     # envío cobrado al comprador
                    "costo_venta": costo_total,            # ML/FIFO + TN (componentes)
                    "costo_venta_tn": float(costo_tn),
                    "gastos":      float(s.gastos),
                    "ingreso_neto":  ingreso_neto,
                    "utilidad_neta": utilidad_neta,
                })
            else:
                # Mes sin ventas para este producto → zeros
                meses_data.append(_empty_month(f"{MESES_ES[month]} {year}", year, month))

        output_products.append({
            "id":            prod.id,
            "sku":           prod.sku,
            "name":          prod.name,
            "ml_item_id":    prod.ml_item_id,
            "active":        prod.active,
            "category_id":   prod.category_id,
            "category_name": cat_map.get(prod.category_id, "Sin categoría"),
            "meses":         meses_data,
        })

    return {
        "meses_labels": meses_labels,
        "products":     output_products,
    }


def _empty_month(label: str, year: int, month: int) -> dict:
    return {
        "label": label, "year": year, "month": month,
        "unidades": 0, "ml_units": 0, "tn_units": 0,
        "ml_pct": 0.0, "tn_pct": 0.0,
        "facturacion": 0.0, "ml_revenue": 0.0, "tn_revenue": 0.0,
        "impuestos": 0.0, "envio": 0.0, "anulaciones": 0.0, "comisiones": 0.0,
        "tn_fees": 0.0, "ingreso_envio": 0.0,
        "costo_venta": 0.0, "costo_venta_tn": 0.0, "gastos": 0.0,
        "ingreso_neto": 0.0, "utilidad_neta": 0.0,
    }
