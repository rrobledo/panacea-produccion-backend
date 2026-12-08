from pydantic import BaseModel, ConfigDict


class InsumoBase(BaseModel):
    nombre: str
    unidad_medida: str = "GR"
    precio: float


class InsumoCreate(InsumoBase):
    cantidad: float


class InsumoUpdate(InsumoBase):
    # Ningún proceso automático toca la cantidad (se quitaron el ajuste de
    # stock y el consumo al iniciar órdenes), así que se edita a mano acá.
    # Opcional para no romper clientes que todavía no la mandan.
    cantidad: float | None = None


class InsumoRead(InsumoBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    cantidad: float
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
            comprometido=comprometido,
            disponible=row.cantidad - comprometido,
        )
