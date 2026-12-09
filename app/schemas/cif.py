from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CategoriaCif = Literal[
    "INMUEBLE", "SERVICIOS", "MANTENIMIENTO", "LIMPIEZA", "PERSONAL_INDIRECTO", "HABILITACIONES", "OTROS",
]


class ImporteItemRead(BaseModel):
    cif_item_id: int
    nombre: str
    categoria: str
    item_gasto_id: int | None
    activo: bool
    orden: int
    importe: float
    estimado: bool
    sugerido: float | None


class DepreciacionBienRead(BaseModel):
    bien_id: int
    nombre: str
    importe: float


class CifMesRead(BaseModel):
    periodo: date
    items: list[ImporteItemRead]
    bienes: list[DepreciacionBienRead]
    total_cif: float
    total_depreciacion: float
    horas_normales: float
    horas_normales_guardadas: bool
    tasa_hora: float
    configurado: bool

    @classmethod
    def from_mes(cls, mes) -> "CifMesRead":
        return cls(
            periodo=mes.periodo,
            items=[ImporteItemRead(**i.__dict__) for i in mes.items],
            bienes=[DepreciacionBienRead(**b.__dict__) for b in mes.bienes],
            total_cif=round(mes.total_cif, 2),
            total_depreciacion=round(mes.total_depreciacion, 2),
            horas_normales=round(mes.horas_normales, 2),
            horas_normales_guardadas=mes.horas_normales_guardadas,
            tasa_hora=round(mes.tasa_hora, 2),
            configurado=mes.configurado,
        )


class ImporteWrite(BaseModel):
    cif_item_id: int
    importe: float = Field(ge=0)


class CifMesWrite(BaseModel):
    importes: list[ImporteWrite] = []
    # None = las horas productivas de la mano de obra del mes.
    horas_normales_mes: float | None = Field(default=None, gt=0)


class CifItemWrite(BaseModel):
    nombre: str = Field(min_length=1, max_length=100)
    categoria: CategoriaCif = "OTROS"
    item_gasto_id: int | None = None
    activo: bool = True
    orden: int = 0


class CifItemRead(CifItemWrite):
    model_config = ConfigDict(from_attributes=True)

    id: int


class BienWrite(BaseModel):
    nombre: str = Field(min_length=1, max_length=100)
    maquina_id: int | None = None
    valor_compra: float = Field(ge=0)
    valor_residual: float = Field(default=0, ge=0)
    vida_util_meses: int = Field(gt=0)
    fecha_alta: date
    fecha_baja: date | None = None

    @model_validator(mode="after")
    def _coherente(self):
        if self.valor_residual > self.valor_compra:
            raise ValueError("El valor residual no puede superar el valor de compra")
        if self.fecha_baja is not None and self.fecha_baja < self.fecha_alta:
            raise ValueError("La fecha de baja no puede ser anterior a la de alta")
        return self


class BienRead(BienWrite):
    model_config = ConfigDict(from_attributes=True)

    id: int
    depreciacion_mensual: float = 0
    depreciacion_mes: float = 0
    meses_restantes: int = 0
