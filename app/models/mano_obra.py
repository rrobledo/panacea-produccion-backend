"""Mano de obra configurable por mes (mano-obra-configurable).

Ver openspec/changes/mano-obra-configurable/design.md (D1) en el repo
`panacea-produccion` y la migración 0037.
"""

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.centro_trabajo import CentroTrabajo  # noqa: F401  (FK costos_centro_trabajo)


class ManoObraPeriodo(Base):
    __tablename__ = "costos_mano_obra_periodo"

    # Primer día del mes.
    periodo: Mapped[date] = mapped_column(Date, primary_key=True)
    sueldo_bruto_promedio: Mapped[float] = mapped_column(Float, default=0)
    # Porcentajes como porcentaje (28.82), no como fracción.
    pct_cargas: Mapped[float] = mapped_column(Float, default=0)
    pct_sac: Mapped[float] = mapped_column(Float, default=0)
    pct_vacaciones: Mapped[float] = mapped_column(Float, default=0)
    actualizado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Personal(Base):
    __tablename__ = "costos_personal"

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(100))
    # Sin uso por ahora: deja lugar a un costo por hora por centro.
    centro_trabajo_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("costos_centro_trabajo.id", ondelete="SET NULL"), default=None
    )
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PersonalHoras(Base):
    __tablename__ = "costos_personal_horas"

    personal_id: Mapped[int] = mapped_column(
        ForeignKey("costos_personal.id", ondelete="CASCADE"), primary_key=True
    )
    periodo: Mapped[date] = mapped_column(Date, primary_key=True)
    horas: Mapped[float] = mapped_column(Float)
