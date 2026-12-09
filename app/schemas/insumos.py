from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


CategoriaInsumo = Literal["MATERIA_PRIMA", "EMPAQUE"]


class InsumoBase(BaseModel):
    nombre: str
    unidad_medida: str = "GR"
    # Precio de la presentación, no de una unidad.
    precio: float


class InsumoCreate(InsumoBase):
    # Stock inicial.
    cantidad: float
    # Si no viene, el router usa `cantidad` cuando es > 0: para un cliente que
    # todavía no conoce este campo (panacea-compras), `cantidad` es la
    # presentación. Misma regla que la migración 0035.
    presentacion_cantidad: float | None = Field(default=None, gt=0)
    categoria: CategoriaInsumo = "MATERIA_PRIMA"


class InsumoUpdate(InsumoBase):
    # Ningún proceso automático toca la cantidad (se quitaron el ajuste de
    # stock y el consumo al iniciar órdenes), así que se edita a mano acá.
    # Los dos son opcionales para no romper clientes que no los mandan: si
    # faltan, se conservan.
    cantidad: float | None = None
    presentacion_cantidad: float | None = Field(default=None, gt=0)
    # Opcional: si no viene, se conserva.
    categoria: CategoriaInsumo | None = None


class InsumoRead(InsumoBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    cantidad: float
    presentacion_cantidad: float | None = None
    precio_unitario: float | None = None
    categoria: str = "MATERIA_PRIMA"
    comprometido: float = 0
    disponible: float = 0
    # Tiene una propuesta de precio desde compras sin resolver.
    precio_propuesto_pendiente: bool = False

    @classmethod
    def from_orm_row(cls, row, comprometido: float = 0, precio_propuesto_pendiente: bool = False) -> "InsumoRead":
        return cls(
            id=row.id,
            nombre=row.nombre,
            unidad_medida=row.unidad_medida,
            cantidad=row.cantidad,
            precio=row.precio,
            presentacion_cantidad=row.presentacion_cantidad,
            precio_unitario=row.precio_unitario,
            categoria=row.categoria or "MATERIA_PRIMA",
            comprometido=comprometido,
            disponible=row.cantidad - comprometido,
            precio_propuesto_pendiente=precio_propuesto_pendiente,
        )


# ── historico-precios-insumos ───────────────────────────────────────────────

class InsumoPrecioRead(BaseModel):
    id: int
    insumo_id: int
    precio: float
    presentacion_cantidad: float | None = None
    precio_unitario: float | None = None
    vigente_desde: date
    origen: str
    estado: str
    usuario: str | None = None
    creado_en: datetime
    resuelto_en: datetime | None = None
    compra_id: int | None = None
    compra_numero: str | None = None
    compra_fecha: date | None = None
    proveedor: str | None = None


class PrecioPropuestoRead(InsumoPrecioRead):
    insumo_nombre: str
    unidad_medida: str
    precio_actual: float | None = None
    presentacion_actual: float | None = None
    precio_unitario_actual: float | None = None
    # Variación del precio unitario propuesto contra el vigente, en %.
    variacion_pct: float | None = None


class AprobarPrecio(BaseModel):
    """Correcciones opcionales al aprobar; lo que no viene queda como se propuso."""

    precio: float | None = Field(default=None, ge=0)
    presentacion_cantidad: float | None = Field(default=None, gt=0)
    vigente_desde: date | None = None
