from __future__ import annotations
from decimal import Decimal
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import String, Boolean, Numeric, ForeignKey, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.sales import MonthlySales
    from app.models.budget import MonthlyBudget


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    products: Mapped[list[Product]] = relationship(back_populates="category")


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)

    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Unit economics
    cost_ratio: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False,
        comment="Costo como fracción del precio (ej: 0.40 = 40%)"
    )
    avg_ticket_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    avg_units_per_month: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)

    # Canal de venta por defecto (fracciones, deben sumar <= 1.0)
    ml_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False, default=Decimal("0.0"),
        comment="Fracción de ventas por MercadoLibre"
    )
    tn_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False, default=Decimal("0.0"),
        comment="Fracción de ventas por TiendaNube"
    )

    ml_item_id: Mapped[str | None] = mapped_column(
        String(30), unique=True, nullable=True, index=True,
        comment="ID de publicación en MercadoLibre (ej: MLA2155533614)"
    )
    tn_product_id: Mapped[str | None] = mapped_column(
        String(30), unique=True, nullable=True, index=True,
        comment="ID de producto en TiendaNube"
    )
    extra_tn_ids: Mapped[str | None] = mapped_column(
        String(255), nullable=True,
        comment="IDs adicionales de TN separados por coma (para productos con múltiples listings en TN)"
    )

    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    category: Mapped[Category | None] = relationship(back_populates="products")
    monthly_sales: Mapped[list[MonthlySales]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )
    monthly_budgets: Mapped[list[MonthlyBudget]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )
