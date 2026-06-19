from __future__ import annotations
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, Index, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Expense(Base):
    """
    Gasto individual del mes (libro de gastos). La suma de los gastos de un mes
    se vuelca a `monthly_sales.gastos` (prorrateado por facturación) para que el
    Dashboard la use en la utilidad neta. Esta tabla es la fuente de verdad de
    los gastos; `monthly_sales.gastos` es un derivado.
    """
    __tablename__ = "expense"
    __table_args__ = (
        Index("ix_expense_year_month", "year", "month"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # Mes contable al que se imputa el gasto
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-12
    # Fecha real del gasto (opcional; default: hoy al crear)
    date: Mapped[date | None] = mapped_column(Date, nullable=True)
    description: Mapped[str] = mapped_column(String(200), nullable=False)
    # Categoría libre (presets sugeridos en la UI)
    category: Mapped[str] = mapped_column(String(50), nullable=False, default="Otros")
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
