from __future__ import annotations
from decimal import Decimal
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    ForeignKey, Integer, Numeric, DateTime,
    UniqueConstraint, CheckConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.product import Product


class MonthlySales(Base):
    """
    Una fila por (producto, año, mes). Todos los montos en moneda local (ARS).

    Las deducciones se guardan como montos absolutos (no porcentajes) para que
    los registros históricos sean precisos si las tasas cambian en el futuro.
    """
    __tablename__ = "monthly_sales"
    __table_args__ = (
        UniqueConstraint("product_id", "year", "month", name="uq_monthly_sales_product_period"),
        CheckConstraint("month >= 1 AND month <= 12", name="ck_monthly_sales_month_range"),
        CheckConstraint("year >= 2000", name="ck_monthly_sales_year_min"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-12

    # Volumen
    unidades: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ml_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tn_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Facturación bruta
    facturacion: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    ml_revenue: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))
    tn_revenue: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False, default=Decimal("0"))

    # Deducciones
    impuestos: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"),
        comment="17.5% de facturación"
    )
    ingreso_envio: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"),
        comment="Ingreso por envío: lo que el comprador paga de envío (suma al "
                "ingreso neto). El costo del envío que paga el vendedor va en `envio`."
    )
    envio: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"),
        comment="4% de facturación"
    )
    anulaciones: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"),
        comment="2% de facturación (devoluciones / contracargos)"
    )
    comisiones: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"),
        comment="12% de facturación (comisiones de plataforma)"
    )
    tn_fees: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"),
        comment="Comisiones del gateway de TiendaNube (Pago Nube/MP). Columna "
                "separada de `comisiones` porque ml_sync SOBREESCRIBE comisiones "
                "con el valor de ML — acá no la pisa nadie más que tn_sync/backfill."
    )

    # Costos
    costo_venta: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"),
        comment="CMV = unidades * cost_ratio * avg_ticket_price"
    )
    gastos: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"),
        comment="Gastos operativos del mes asignados a este producto"
    )
    costo_venta_tn: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0"),
        comment="COGS de las ventas TN (tn_sync, derivado de componentes × costo "
                "pool FIFO). Separado de costo_venta porque dashboard_stock_sync "
                "(ML/FIFO) sobreescribe costo_venta. Solo desde junio 2026; en "
                "meses históricos el total ya está en costo_venta (no duplicar)."
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    product: Mapped[Product] = relationship(back_populates="monthly_sales")

    @property
    def ingreso_neto(self) -> Decimal:
        """
        Facturación + ingreso por envío (lo que paga el comprador) menos todas las
        deducciones de plataforma (ML y TN). El costo del envío va en `envio`.
        """
        return (self.facturacion + self.ingreso_envio - self.impuestos - self.envio
                - self.anulaciones - self.comisiones - self.tn_fees)

    @property
    def utilidad_neta(self) -> Decimal:
        """Ingreso neto menos CMV (ML + TN) y gastos."""
        return self.ingreso_neto - self.costo_venta - self.costo_venta_tn - self.gastos
