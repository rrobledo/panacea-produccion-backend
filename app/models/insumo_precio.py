"""Historial de precios de insumos (historico-precios-insumos).

Ver openspec/changes/historico-precios-insumos/design.md (D1-D2) en el repo
`panacea-produccion` y la migración 0036.
"""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.compra import CompraDetalle  # noqa: F401  (FK compras_compra_detalle)
from app.models.insumos import Insumos
from app.models.user import User  # noqa: F401  (FK users)

ORIGEN_MANUAL = "MANUAL"
ORIGEN_COMPRA = "COMPRA"

ESTADO_PROPUESTO = "PROPUESTO"
ESTADO_APROBADO = "APROBADO"
ESTADO_RECHAZADO = "RECHAZADO"


class InsumoPrecio(Base):
    __tablename__ = "costos_insumo_precio"

    id: Mapped[int] = mapped_column(primary_key=True)
    insumo_id: Mapped[int] = mapped_column(ForeignKey("costos_insumos.id", ondelete="CASCADE"))
    # Precio de la presentación, sin IVA.
    precio: Mapped[float] = mapped_column(Float)
    presentacion_cantidad: Mapped[float | None] = mapped_column(Float, default=None)
    vigente_desde: Mapped[date] = mapped_column(Date)
    origen: Mapped[str] = mapped_column(String(20))
    estado: Mapped[str] = mapped_column(String(20))
    compra_detalle_id: Mapped[int | None] = mapped_column(
        ForeignKey("compras_compra_detalle.id", ondelete="SET NULL"), default=None
    )
    usuario_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), default=None)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resuelto_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    insumo: Mapped[Insumos] = relationship(lazy="joined")

    @property
    def precio_unitario(self) -> float | None:
        """Mismo cálculo que `Insumos.precio_unitario`; None sin presentación."""
        if not self.presentacion_cantidad:
            return None
        return (self.precio or 0) / self.presentacion_cantidad
