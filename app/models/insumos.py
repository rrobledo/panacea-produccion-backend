from sqlalchemy import Float, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Insumos(Base):
    __tablename__ = "costos_insumos"

    id: Mapped[int] = mapped_column(primary_key=True)
    codigo: Mapped[str] = mapped_column(String(50), default="")
    nombre: Mapped[str] = mapped_column(String(250))
    unidad_medida: Mapped[str] = mapped_column(String(10), default="GR")
    # Stock. No interviene en ningún costo (ver migración 0035).
    cantidad: Mapped[float] = mapped_column(Float)
    # Precio de la presentación de compra, no de una unidad.
    precio: Mapped[float] = mapped_column(Float)
    # Unidades de `unidad_medida` que trae la presentación a la que corresponde
    # `precio` (una bolsa de 25.000 GR). NULL si no se pudo determinar.
    presentacion_cantidad: Mapped[float | None] = mapped_column(Float, default=None)
    # MATERIA_PRIMA o EMPAQUE: el empaque suma al costo en un renglón aparte y
    # no lleva merma general (costo-fabrica-y-precios-sugeridos).
    categoria: Mapped[str] = mapped_column(String(20), default="MATERIA_PRIMA")

    @property
    def precio_unitario(self) -> float | None:
        """Costo de una unidad de `unidad_medida`; None sin presentación."""
        if not self.presentacion_cantidad:
            return None
        return (self.precio or 0) / self.presentacion_cantidad
