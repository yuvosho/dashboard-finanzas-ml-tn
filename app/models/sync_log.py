from __future__ import annotations
from datetime import datetime

from sqlalchemy import String, DateTime, Integer, Text, Enum, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ApiSyncLog(Base):
    """
    Registro de auditoría de cada sincronización con ML o TiendaNube.
    """
    __tablename__ = "api_sync_logs"

    id: Mapped[int] = mapped_column(primary_key=True)

    source: Mapped[str] = mapped_column(
        Enum("mercadolibre", "tiendanube", name="sync_source_enum"),
        nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        Enum("started", "success", "partial", "failed", name="sync_status_enum"),
        nullable=False, default="started"
    )

    # Período sincronizado
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    month: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Contadores
    orders_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    orders_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    orders_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
