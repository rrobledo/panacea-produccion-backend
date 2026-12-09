"""Costo por hora de la planta por mes (mano-obra-configurable, design.md D2).

    costo_empresa_persona = sueldo × (1 + (cargas + sac + vacaciones) / 100)
    costo_hora            = costo_empresa_persona × personas con horas ÷ Σ horas

Un mes sin parámetros toma los del último mes anterior que los tenga; una
persona activa sin horas en el mes, las suyas del último mes anterior. Lo
copiado se marca, y guardar el mes lo confirma.
"""

from dataclasses import dataclass, field
from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mano_obra import ManoObraPeriodo, Personal, PersonalHoras
from app.services.personal_service import calcular_liquidacion

PCT_SAC_POR_DEFECTO = 8.33
PCT_VACACIONES_POR_DEFECTO = 0.0
ALICUOTA_ART_POR_DEFECTO = 5.0
PENDIENTE_SIN_CONFIGURAR = "Mano de obra sin configurar"


def pct_cargas_por_defecto() -> float:
    """Contribuciones patronales de `calcular_liquidacion` con ART 5 % (28,82)."""
    liq = calcular_liquidacion(sueldo_bruto=100, alicuota_art=ALICUOTA_ART_POR_DEFECTO)
    return round(liq["total_cargas_patronales"], 2)


def hoy() -> date:
    return date.today()


def periodo_actual() -> date:
    """Primer día del mes en curso; aparte para poder fijarlo en los tests."""
    return hoy().replace(day=1)


def parse_periodo(valor: str | None) -> date:
    """`YYYY-MM` → primer día del mes. Sin valor, el mes en curso."""
    if not valor:
        return periodo_actual()
    try:
        anio, mes = valor.split("-")
        return date(int(anio), int(mes), 1)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="El período debe tener el formato YYYY-MM"
        ) from None


@dataclass
class HorasPersona:
    personal_id: int
    nombre: str
    activo: bool
    horas: float
    copiado: bool


@dataclass
class ManoObraMes:
    periodo: date
    sueldo_bruto_promedio: float
    pct_cargas: float
    pct_sac: float
    pct_vacaciones: float
    # Los parámetros salen de un mes anterior (o son los valores por defecto).
    copiado: bool
    personas: list[HorasPersona] = field(default_factory=list)

    @property
    def costo_empresa_persona(self) -> float:
        pct = self.pct_cargas + self.pct_sac + self.pct_vacaciones
        return self.sueldo_bruto_promedio * (1 + pct / 100)

    @property
    def horas_totales(self) -> float:
        return sum(p.horas for p in self.personas)

    @property
    def personas_con_horas(self) -> int:
        return sum(1 for p in self.personas if p.horas > 0)

    @property
    def configurado(self) -> bool:
        return self.sueldo_bruto_promedio > 0 and self.horas_totales > 0

    @property
    def costo_hora(self) -> float:
        if not self.configurado:
            return 0.0
        return self.costo_empresa_persona * self.personas_con_horas / self.horas_totales


async def resolver(session: AsyncSession, periodo: date | None = None) -> ManoObraMes:
    periodo = periodo or periodo_actual()

    fila = (
        await session.execute(
            select(ManoObraPeriodo)
            .where(ManoObraPeriodo.periodo <= periodo)
            .order_by(ManoObraPeriodo.periodo.desc())
            .limit(1)
        )
    ).scalars().first()
    if fila is None:
        mes = ManoObraMes(
            periodo=periodo,
            sueldo_bruto_promedio=0.0,
            pct_cargas=pct_cargas_por_defecto(),
            pct_sac=PCT_SAC_POR_DEFECTO,
            pct_vacaciones=PCT_VACACIONES_POR_DEFECTO,
            copiado=True,
        )
    else:
        mes = ManoObraMes(
            periodo=periodo,
            sueldo_bruto_promedio=fila.sueldo_bruto_promedio,
            pct_cargas=fila.pct_cargas,
            pct_sac=fila.pct_sac,
            pct_vacaciones=fila.pct_vacaciones,
            copiado=fila.periodo != periodo,
        )

    personal = (await session.execute(select(Personal).order_by(Personal.nombre, Personal.id))).scalars().all()
    # Las horas del mes y, para cada persona, las de su último mes anterior.
    horas = (
        await session.execute(
            select(PersonalHoras)
            .where(PersonalHoras.periodo <= periodo)
            .order_by(PersonalHoras.personal_id, PersonalHoras.periodo.desc())
        )
    ).scalars().all()
    ultima: dict[int, PersonalHoras] = {}
    for h in horas:
        ultima.setdefault(h.personal_id, h)

    for persona in personal:
        h = ultima.get(persona.id)
        if h is not None and h.periodo == periodo:
            mes.personas.append(HorasPersona(persona.id, persona.nombre, persona.activo, h.horas, False))
        elif persona.activo:
            mes.personas.append(
                HorasPersona(persona.id, persona.nombre, persona.activo, h.horas if h else 0.0, True)
            )
    return mes


async def guardar(
    session: AsyncSession,
    periodo: date,
    sueldo_bruto_promedio: float,
    pct_cargas: float,
    pct_sac: float,
    pct_vacaciones: float,
    horas: list[tuple[int, float]],
) -> None:
    fila = await session.get(ManoObraPeriodo, periodo)
    if fila is None:
        fila = ManoObraPeriodo(periodo=periodo)
        session.add(fila)
    fila.sueldo_bruto_promedio = sueldo_bruto_promedio
    fila.pct_cargas = pct_cargas
    fila.pct_sac = pct_sac
    fila.pct_vacaciones = pct_vacaciones

    ids = [pid for pid, _ in horas]
    if ids:
        existentes = {
            p.id for p in (await session.execute(select(Personal).where(Personal.id.in_(ids)))).scalars().all()
        }
        faltan = set(ids) - existentes
        if faltan:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"No existe el personal {sorted(faltan)}",
            )
    for personal_id, valor in horas:
        h = await session.get(PersonalHoras, (personal_id, periodo))
        if h is None:
            session.add(PersonalHoras(personal_id=personal_id, periodo=periodo, horas=valor))
        else:
            h.horas = valor
    await session.commit()
