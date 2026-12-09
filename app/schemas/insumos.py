from pydantic import BaseModel, ConfigDict, Field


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


class InsumoUpdate(InsumoBase):
    # Ningún proceso automático toca la cantidad (se quitaron el ajuste de
    # stock y el consumo al iniciar órdenes), así que se edita a mano acá.
    # Los dos son opcionales para no romper clientes que no los mandan: si
    # faltan, se conservan.
    cantidad: float | None = None
    presentacion_cantidad: float | None = Field(default=None, gt=0)


class InsumoRead(InsumoBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    cantidad: float
    presentacion_cantidad: float | None = None
    precio_unitario: float | None = None
    comprometido: float = 0
    disponible: float = 0

    @classmethod
    def from_orm_row(cls, row, comprometido: float = 0) -> "InsumoRead":
        return cls(
            id=row.id,
            nombre=row.nombre,
            unidad_medida=row.unidad_medida,
            cantidad=row.cantidad,
            precio=row.precio,
            presentacion_cantidad=row.presentacion_cantidad,
            precio_unitario=row.precio_unitario,
            comprometido=comprometido,
            disponible=row.cantidad - comprometido,
        )
