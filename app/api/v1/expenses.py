"""
Libro de gastos del mes.

Cada gasto es un ítem individual (fecha, descripción, categoría, monto) imputado
a un mes contable (year/month). La SUMA de los gastos de un mes se vuelca a
`monthly_sales.gastos` (prorrateado por facturación) reutilizando el mismo
mecanismo que `/sync/load-month-financials`, así el Dashboard no cambia su
matemática: sigue leyendo `monthly_sales.gastos` para la utilidad neta.
"""
from __future__ import annotations
import logging
from datetime import date as date_type
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.api.v1.sync import _load_month_financials_sync
from app.models.expense import Expense

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/expenses", tags=["expenses"])

# Categorías sugeridas para la UI (se guardan como string libre).
CATEGORIES = [
    "Publicidad", "Sueldos", "Alquiler", "Impuestos",
    "Logística/Envíos", "Servicios", "Mercadería/Insumos", "Otros",
]


# ── Schemas ───────────────────────────────────────────────────────────────────

class ExpenseCreate(BaseModel):
    year: int
    month: int
    date: date_type | None = None
    description: str
    category: str = "Otros"
    amount: Decimal


class ExpenseUpdate(BaseModel):
    year: int | None = None
    month: int | None = None
    date: date_type | None = None
    description: str | None = None
    category: str | None = None
    amount: Decimal | None = None


class ExpenseOut(BaseModel):
    id: int
    year: int
    month: int
    date: date_type | None
    description: str
    category: str
    amount: float
    model_config = {"from_attributes": True}


# ── Helper: vuelca el total del mes a monthly_sales.gastos (prorrateo) ─────────

async def _sync_month_gastos(db: AsyncSession, year: int, month: int) -> None:
    """
    Recalcula el total de gastos del mes y lo prorratea sobre monthly_sales.gastos.
    Reutiliza _load_month_financials_sync (rama gastos). Si el mes no tiene filas
    en monthly_sales todavía, esa función no escribe nada (no rompe).

    BEST-EFFORT: el alta/edición/borrado del gasto YA está commiteada antes de
    llamar acá. Si el prorrateo falla (mes sin ventas, schema, etc.), se loguea y
    se descarta — NUNCA debe tirar la operación del gasto ni devolver 500. El
    gasto queda guardado y el prorrateo se reintenta en la próxima mutación.
    """
    try:
        total = (await db.execute(
            select(func.coalesce(func.sum(Expense.amount), 0)).where(
                Expense.year == year, Expense.month == month
            )
        )).scalar() or 0
        await run_in_threadpool(
            _load_month_financials_sync, year, month, None, float(total), None
        )
    except Exception as exc:  # noqa: BLE001 — best-effort, no romper el alta del gasto
        logger.warning("No se pudo prorratear gastos a monthly_sales %s-%02d: %s",
                       year, month, exc)


# ── Endpoints ───────────────────────────────────────────────────────────────

@router.get("")
async def list_expenses(year: int, month: int, db: AsyncSession = Depends(get_db)):
    """Gastos de un mes: ítems + total + desglose por categoría."""
    rows = (await db.execute(
        select(Expense)
        .where(Expense.year == year, Expense.month == month)
        .order_by(Expense.date.desc().nullslast(), Expense.id.desc())
    )).scalars().all()

    total = sum((r.amount for r in rows), Decimal("0"))
    by_cat: dict[str, Decimal] = {}
    for r in rows:
        by_cat[r.category] = by_cat.get(r.category, Decimal("0")) + r.amount
    by_category = sorted(
        [{"category": k, "total": float(v)} for k, v in by_cat.items()],
        key=lambda x: -x["total"],
    )

    return {
        "year": year,
        "month": month,
        "total": float(total),
        "by_category": by_category,
        "items": [ExpenseOut.model_validate(r) for r in rows],
        "categories": CATEGORIES,
    }


@router.post("", response_model=ExpenseOut, status_code=201)
async def create_expense(body: ExpenseCreate, db: AsyncSession = Depends(get_db)):
    if not (1 <= body.month <= 12):
        raise HTTPException(422, "month debe estar entre 1 y 12")
    if body.amount <= 0:
        raise HTTPException(422, "El monto debe ser mayor a 0")

    exp = Expense(
        year=body.year,
        month=body.month,
        date=body.date or date_type.today(),
        description=(body.description or "").strip()[:200] or "Gasto",
        category=((body.category or "Otros").strip()[:50]) or "Otros",
        amount=body.amount,
    )
    db.add(exp)
    await db.commit()
    await db.refresh(exp)
    await _sync_month_gastos(db, exp.year, exp.month)
    return exp


@router.patch("/{expense_id}", response_model=ExpenseOut)
async def update_expense(expense_id: int, body: ExpenseUpdate, db: AsyncSession = Depends(get_db)):
    exp = await db.get(Expense, expense_id)
    if not exp:
        raise HTTPException(404, "Gasto no encontrado")

    old_year, old_month = exp.year, exp.month
    data = body.model_dump(exclude_none=True)
    if "month" in data and not (1 <= data["month"] <= 12):
        raise HTTPException(422, "month debe estar entre 1 y 12")
    if "amount" in data and data["amount"] <= 0:
        raise HTTPException(422, "El monto debe ser mayor a 0")
    if "description" in data:
        data["description"] = str(data["description"]).strip()[:200] or "Gasto"
    if "category" in data:
        data["category"] = (str(data["category"]).strip()[:50]) or "Otros"
    for k, v in data.items():
        setattr(exp, k, v)

    await db.commit()
    await db.refresh(exp)

    # Recalcular el mes actual y, si cambió de mes, también el anterior.
    await _sync_month_gastos(db, exp.year, exp.month)
    if (old_year, old_month) != (exp.year, exp.month):
        await _sync_month_gastos(db, old_year, old_month)
    return exp


@router.delete("/{expense_id}", status_code=204)
async def delete_expense(expense_id: int, db: AsyncSession = Depends(get_db)):
    exp = await db.get(Expense, expense_id)
    if not exp:
        raise HTTPException(404, "Gasto no encontrado")
    year, month = exp.year, exp.month
    await db.delete(exp)
    await db.commit()
    await _sync_month_gastos(db, year, month)
