"""Costos indirectos de fábrica (CIF) y depreciación por mes (cif-y-depreciacion D2).

    tasa_hora = (Σ importes CIF + depreciación del mes) ÷ horas normales

Cada producto absorbe sus horas de mano de obra × tasa_hora. Las horas
normales son las guardadas para el mes o, sin ellas, las horas productivas de
la mano de obra del mes (mano-obra-configurable).
"""

from dataclasses import dataclass, field
from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cif import Bien, CifItem, CifValor, ParametrosPeriodo
from app.models.compra import Compra, CompraDetalle
from app.services import mano_obra_service
from app.services.mano_obra_service import ManoObraMes

PENDIENTE_SIN_CONFIGURAR = "Costos de fábrica sin configurar"


def _mes(fecha: date) -> date:
    return fecha.replace(day=1)


def _siguiente_mes(periodo: date) -> date:
    return date(periodo.year + periodo.month // 12, periodo.month % 12 + 1, 1)


def _meses_entre(desde: date, hasta: date) -> int:
    return (hasta.year - desde.year) * 12 + hasta.month - desde.month


def depreciacion_mensual(bien: Bien) -> float:
    return (bien.valor_compra - bien.valor_residual) / bien.vida_util_meses


def depreciacion_en(bien: Bien, periodo: date) -> float:
    """Lineal desde el mes de alta, durante la vida útil, hasta el mes de baja inclusive."""
    alta = _mes(bien.fecha_alta)
    if periodo < alta or _meses_entre(alta, periodo) >= bien.vida_util_meses:
        return 0.0
    if bien.fecha_baja is not None and periodo > _mes(bien.fecha_baja):
        return 0.0
    return depreciacion_mensual(bien)


def meses_restantes(bien: Bien, periodo: date) -> int:
    """Meses de depreciación que quedan después de `periodo`."""
    alta = _mes(bien.fecha_alta)
    fin = bien.vida_util_meses - max(_meses_entre(alta, periodo) + 1, 0)
    if bien.fecha_baja is not None:
        fin = min(fin, _meses_entre(periodo, _mes(bien.fecha_baja)))
    return max(fin, 0)


@dataclass
class ImporteItem:
    cif_item_id: int
    nombre: str
    categoria: str
    item_gasto_id: int | None
    activo: bool
    orden: int
    importe: float
    estimado: bool
    sugerido: float | None


@dataclass
class DepreciacionBien:
    bien_id: int
    nombre: str
    importe: float


@dataclass
class CifMes:
    periodo: date
    items: list[ImporteItem] = field(default_factory=list)
    bienes: list[DepreciacionBien] = field(default_factory=list)
    horas_normales: float = 0.0
    horas_normales_guardadas: bool = False

    @property
    def total_cif(self) -> float:
        return sum(i.importe for i in self.items)

    @property
    def total_depreciacion(self) -> float:
        return sum(b.importe for b in self.bienes)

    @property
    def total(self) -> float:
        return self.total_cif + self.total_depreciacion

    @property
    def configurado(self) -> bool:
        return self.total > 0 and self.horas_normales > 0

    @property
    def tasa_hora(self) -> float:
        return self.total / self.horas_normales if self.horas_normales > 0 else 0.0


async def sugerencias(session: AsyncSession, periodo: date) -> dict[int, float]:
    """Neto sin IVA de las compras del mes, por ítem de gasto."""
    filas = (
        await session.execute(
            select(CompraDetalle.item_gasto_id, func.sum(CompraDetalle.importe_neto))
            .join(Compra, Compra.id == CompraDetalle.compra_id)
            .where(
                CompraDetalle.item_gasto_id.is_not(None),
                Compra.fecha >= periodo,
                Compra.fecha < _siguiente_mes(periodo),
            )
            .group_by(CompraDetalle.item_gasto_id)
        )
    ).all()
    return {item_gasto_id: float(total or 0) for item_gasto_id, total in filas}


async def resolver(
    session: AsyncSession,
    periodo: date | None = None,
    mano_obra: ManoObraMes | None = None,
    con_sugerencias: bool = False,
) -> CifMes:
    periodo = periodo or mano_obra_service.periodo_actual()
    mes = CifMes(periodo=periodo)

    items = (await session.execute(select(CifItem).order_by(CifItem.orden, CifItem.id))).scalars().all()
    valores = (
        await session.execute(
            select(CifValor)
            .where(CifValor.periodo <= periodo)
            .order_by(CifValor.cif_item_id, CifValor.periodo.desc())
        )
    ).scalars().all()
    ultimo: dict[int, CifValor] = {}
    for v in valores:
        ultimo.setdefault(v.cif_item_id, v)
    sugeridos = await sugerencias(session, periodo) if con_sugerencias else {}

    for item in items:
        v = ultimo.get(item.id)
        if v is not None and v.periodo == periodo:
            importe, estimado = v.importe, False
        elif item.activo and v is not None:
            importe, estimado = v.importe, True
        else:
            importe, estimado = 0.0, False
        mes.items.append(
            ImporteItem(
                cif_item_id=item.id, nombre=item.nombre, categoria=item.categoria,
                item_gasto_id=item.item_gasto_id, activo=item.activo, orden=item.orden,
                importe=importe, estimado=estimado,
                sugerido=sugeridos.get(item.item_gasto_id) if item.item_gasto_id else None,
            )
        )

    for bien in (await session.execute(select(Bien).order_by(Bien.nombre))).scalars().all():
        importe = depreciacion_en(bien, periodo)
        if importe:
            mes.bienes.append(DepreciacionBien(bien.id, bien.nombre, importe))

    parametros = await session.get(ParametrosPeriodo, periodo)
    if parametros is not None and parametros.horas_normales_mes:
        mes.horas_normales = parametros.horas_normales_mes
        mes.horas_normales_guardadas = True
    else:
        if mano_obra is None or mano_obra.periodo != periodo:
            mano_obra = await mano_obra_service.resolver(session, periodo)
        mes.horas_normales = mano_obra.horas_totales
    return mes


async def guardar(
    session: AsyncSession,
    periodo: date,
    importes: list[tuple[int, float]],
    horas_normales_mes: float | None,
) -> None:
    ids = [i for i, _ in importes]
    if ids:
        existentes = set(
            (await session.execute(select(CifItem.id).where(CifItem.id.in_(ids)))).scalars().all()
        )
        faltan = set(ids) - existentes
        if faltan:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=f"No existe el ítem de CIF {sorted(faltan)}"
            )
    for cif_item_id, importe in importes:
        v = await session.get(CifValor, (cif_item_id, periodo))
        if v is None:
            session.add(CifValor(cif_item_id=cif_item_id, periodo=periodo, importe=importe))
        else:
            v.importe = importe

    parametros = await session.get(ParametrosPeriodo, periodo)
    if parametros is None:
        parametros = ParametrosPeriodo(periodo=periodo)
        session.add(parametros)
    parametros.horas_normales_mes = horas_normales_mes
    await session.commit()
