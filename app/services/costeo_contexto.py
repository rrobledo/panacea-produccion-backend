"""Valores de un mes para costear (cierre-mensual-costos D2 y D3).

Un único punto decide con qué se costea un mes: la mano de obra, el CIF, la
depreciación y los porcentajes de ese mes, y el precio de cada insumo vigente
en la fecha de corte (el último día del mes, u hoy si el mes está en curso).
Sin período, es el mes en curso: los resultados de hoy no cambian.
"""

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import cif_service, mano_obra_service, precio_sugerido_service
from app.services.cif_service import CifMes
from app.services.mano_obra_service import ManoObraMes
from app.services.precio_sugerido_service import ParametrosMes

_PRECIOS_A_FECHA = text(
    """
    select distinct on (insumo_id) insumo_id, precio, presentacion_cantidad
      from costos_insumo_precio
     where estado = 'APROBADO' and vigente_desde <= :fecha
     order by insumo_id, vigente_desde desc, id desc
    """
)


def fecha_corte(periodo: date) -> date:
    """Último día del mes, u hoy si el mes es el actual o uno posterior."""
    if periodo >= mano_obra_service.periodo_actual():
        return mano_obra_service.hoy()
    return periodo.replace(day=monthrange(periodo.year, periodo.month)[1])


@dataclass
class PreciosInsumo:
    """Precio por unidad de cada insumo a una fecha.

    Un insumo sin historial a esa fecha usa sus valores actuales. Para el mes
    en curso no se lee el historial: la fase 2 mantiene el insumo sincronizado
    con su precio vigente.
    """

    historial: dict[int, float | None] = field(default_factory=dict)

    @classmethod
    async def cargar(cls, session: AsyncSession, fecha: date | None) -> "PreciosInsumo":
        if fecha is None:
            return cls()
        filas = (await session.execute(_PRECIOS_A_FECHA, {"fecha": fecha})).all()
        return cls({
            f.insumo_id: (f.precio or 0) / f.presentacion_cantidad if f.presentacion_cantidad else None
            for f in filas
        })

    def precio_unitario(self, insumo) -> float | None:
        if insumo.id in self.historial:
            return self.historial[insumo.id]
        return insumo.precio_unitario


@dataclass
class ContextoCosteo:
    periodo: date
    fecha_corte: date
    mano_obra: ManoObraMes
    cif: CifMes
    parametros: ParametrosMes
    precios: PreciosInsumo

    @property
    def es_actual(self) -> bool:
        return self.periodo >= mano_obra_service.periodo_actual()


async def para(session: AsyncSession, periodo: date | None = None) -> ContextoCosteo:
    periodo = (periodo or mano_obra_service.periodo_actual()).replace(day=1)
    corte = fecha_corte(periodo)
    mano_obra = await mano_obra_service.resolver(session, periodo)
    cif = await cif_service.resolver(session, periodo, mano_obra=mano_obra)
    parametros = await precio_sugerido_service.parametros(session, periodo)
    actual = periodo >= mano_obra_service.periodo_actual()
    precios = await PreciosInsumo.cargar(session, None if actual else corte)
    return ContextoCosteo(periodo, corte, mano_obra, cif, parametros, precios)
