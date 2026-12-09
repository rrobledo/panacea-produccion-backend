"""Cierre mensual de costos (cierre-mensual-costos D1, migración 0040)."""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

ESTADO_ABIERTO = "ABIERTO"
ESTADO_CERRADO = "CERRADO"


class CierrePeriodo(Base):
    __tablename__ = "costos_cierre_periodo"

    periodo: Mapped[date] = mapped_column(Date, primary_key=True)
    estado: Mapped[str] = mapped_column(String(10))
    cerrado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    cerrado_por: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), default=None)
    reabierto_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    reabierto_por: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), default=None)
    veces_reabierto: Mapped[int] = mapped_column(Integer, default=0)


class CierreProducto(Base):
    __tablename__ = "costos_cierre_producto"

    periodo: Mapped[date] = mapped_column(
        Date, ForeignKey("costos_cierre_periodo.periodo", ondelete="CASCADE"), primary_key=True
    )
    producto_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("costos_productos.id", ondelete="CASCADE"), primary_key=True
    )
    producto_nombre: Mapped[str] = mapped_column(String(255))
    categoria: Mapped[str | None] = mapped_column(String(100), default=None)
    mp: Mapped[float] = mapped_column(Float)
    empaque: Mapped[float] = mapped_column(Float)
    merma: Mapped[float] = mapped_column(Float)
    mo: Mapped[float] = mapped_column(Float)
    cif: Mapped[float] = mapped_column(Float)
    costo_fabrica: Mapped[float] = mapped_column(Float)
    precio_fabrica: Mapped[float] = mapped_column(Float)
    precio_local_sugerido: Mapped[float] = mapped_column(Float)
    precio_local_sugerido_iva: Mapped[float] = mapped_column(Float)
    pct_fabrica: Mapped[float] = mapped_column(Float)
    pct_locales: Mapped[float] = mapped_column(Float)
    costo_hora_mo: Mapped[float] = mapped_column(Float)
    tasa_cif_hora: Mapped[float] = mapped_column(Float)
    motor: Mapped[str] = mapped_column(String(10))
    resultado: Mapped[dict] = mapped_column(JSONB)
    detalle_insumos: Mapped[list] = mapped_column(JSONB, default=list)
    pendientes: Mapped[list] = mapped_column(JSONB, default=list)
