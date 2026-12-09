from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class HorasPersonaRead(BaseModel):
    personal_id: int
    nombre: str
    activo: bool
    horas: float
    copiado: bool


class ManoObraMesRead(BaseModel):
    periodo: date
    sueldo_bruto_promedio: float
    pct_cargas: float
    pct_sac: float
    pct_vacaciones: float
    copiado: bool
    configurado: bool
    personas: list[HorasPersonaRead]
    costo_empresa_persona: float
    horas_totales: float
    costo_hora: float

    @classmethod
    def from_mes(cls, mes) -> "ManoObraMesRead":
        return cls(
            periodo=mes.periodo,
            sueldo_bruto_promedio=mes.sueldo_bruto_promedio,
            pct_cargas=mes.pct_cargas,
            pct_sac=mes.pct_sac,
            pct_vacaciones=mes.pct_vacaciones,
            copiado=mes.copiado,
            configurado=mes.configurado,
            personas=[HorasPersonaRead(**p.__dict__) for p in mes.personas],
            costo_empresa_persona=round(mes.costo_empresa_persona, 2),
            horas_totales=round(mes.horas_totales, 2),
            costo_hora=round(mes.costo_hora, 2),
        )


class HorasWrite(BaseModel):
    personal_id: int
    horas: float = Field(ge=0)


class ManoObraMesWrite(BaseModel):
    sueldo_bruto_promedio: float = Field(ge=0)
    pct_cargas: float = Field(ge=0, le=200)
    pct_sac: float = Field(ge=0, le=200)
    pct_vacaciones: float = Field(ge=0, le=200)
    horas: list[HorasWrite] = []


class PersonalWrite(BaseModel):
    nombre: str = Field(min_length=1, max_length=100)
    activo: bool = True


class PersonalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    nombre: str
    activo: bool
