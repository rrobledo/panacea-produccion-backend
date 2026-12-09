"""Costos indirectos de fábrica y depreciación (cif-y-depreciacion).

Ver openspec/changes/cif-y-depreciacion/design.md (D1) en el repo
`panacea-produccion` y la migración 0038.
"""

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.item_gasto import ItemGasto  # noqa: F401  (FK compras_item_gasto)
from app.models.procesos import Proceso  # noqa: F401  (registra Proceso antes que Maquina)
from app.models.maquinaria import Maquina  # noqa: F401  (FK maquinaria_maquina)

CATEGORIAS_CIF = (
    "INMUEBLE", "SERVICIOS", "MANTENIMIENTO", "LIMPIEZA", "PERSONAL_INDIRECTO", "HABILITACIONES", "OTROS",
)


class CifItem(Base):
    __tablename__ = "costos_cif_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(100))
    categoria: Mapped[str] = mapped_column(String(30), default="OTROS")
    item_gasto_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("compras_item_gasto.id", ondelete="SET NULL"), default=None
    )
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    orden: Mapped[int] = mapped_column(Integer, default=0)


class CifValor(Base):
    __tablename__ = "costos_cif_valor"

    cif_item_id: Mapped[int] = mapped_column(
        ForeignKey("costos_cif_item.id", ondelete="CASCADE"), primary_key=True
    )
    periodo: Mapped[date] = mapped_column(Date, primary_key=True)
    importe: Mapped[float] = mapped_column(Float)
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Bien(Base):
    __tablename__ = "costos_bien"

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(100))
    maquina_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("maquinaria_maquina.id", ondelete="SET NULL"), default=None, unique=True
    )
    valor_compra: Mapped[float] = mapped_column(Float)
    valor_residual: Mapped[float] = mapped_column(Float, default=0)
    vida_util_meses: Mapped[int] = mapped_column(Integer)
    fecha_alta: Mapped[date] = mapped_column(Date)
    fecha_baja: Mapped[date | None] = mapped_column(Date, default=None)


class ParametrosPeriodo(Base):
    """Parámetros de costos por mes; la fase 5 le suma columnas."""

    __tablename__ = "costos_parametros_periodo"

    periodo: Mapped[date] = mapped_column(Date, primary_key=True)
    # None = las horas productivas de la mano de obra del mes.
    horas_normales_mes: Mapped[float | None] = mapped_column(Float, default=None)
