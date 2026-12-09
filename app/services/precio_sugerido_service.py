"""Porcentajes de fábrica y de locales y precios sugeridos
(costo-fabrica-y-precios-sugeridos D2, D3).

    precio_fabrica        = costo_fabrica × (1 + % fábrica)
    precio_local_sugerido = precio_fabrica × (1 + % locales)            (sin IVA)
    precio_local_iva      = precio_local_sugerido × (1 + % IVA), redondeado hacia arriba

Cada campo del mes se resuelve por separado: el valor del mes o el del último
mes anterior que lo tenga. Los % fábrica y % locales se pueden sobrescribir
por categoría de producto y por producto; gana el más específico.
"""

import math
from dataclasses import dataclass, field
from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cif import ParametrosPeriodo, PorcentajeOverride
from app.models.productos import Productos
from app.services import mano_obra_service

PENDIENTE_SIN_CONFIGURAR = "Porcentajes sin configurar"

CAMPOS = ("pct_fabrica", "pct_locales", "pct_merma_general", "pct_iva", "redondeo_precio")
POR_DEFECTO = {"pct_fabrica": 0.0, "pct_locales": 0.0, "pct_merma_general": 0.0, "pct_iva": 21.0, "redondeo_precio": None}


@dataclass
class Override:
    pct_fabrica: float | None
    pct_locales: float | None


@dataclass
class ParametrosMes:
    periodo: date
    pct_fabrica: float = 0.0
    pct_locales: float = 0.0
    pct_merma_general: float = 0.0
    pct_iva: float = 21.0
    redondeo_precio: float | None = None
    # Campos que salen de un mes anterior o del valor por defecto.
    copiados: list[str] = field(default_factory=list)
    configurado: bool = False
    por_categoria: dict[str, Override] = field(default_factory=dict)
    por_producto: dict[int, Override] = field(default_factory=dict)

    def porcentajes_de(self, producto: Productos) -> tuple[float, float]:
        """(% fábrica, % locales) del producto: producto > categoría > general."""
        resultado = []
        for campo in ("pct_fabrica", "pct_locales"):
            valor = getattr(self, campo)
            for override in (self.por_categoria.get(producto.categoria), self.por_producto.get(producto.id)):
                if override is not None and getattr(override, campo) is not None:
                    valor = getattr(override, campo)
            resultado.append(valor)
        return resultado[0], resultado[1]

    def precios(self, costo_fabrica: float, pct_fabrica: float, pct_locales: float) -> dict:
        precio_fabrica = costo_fabrica * (1 + pct_fabrica / 100)
        local = precio_fabrica * (1 + pct_locales / 100)
        local_iva = round(local * (1 + self.pct_iva / 100), 2)
        if self.redondeo_precio:
            # round() antes de ceil para que 650.0000001 no salte a 660.
            local_iva = math.ceil(round(local_iva / self.redondeo_precio, 6)) * self.redondeo_precio
        return {
            "precio_fabrica": round(precio_fabrica, 2),
            "precio_local_sugerido": round(local, 2),
            "precio_local_sugerido_iva": round(local_iva, 2),
        }


async def parametros(session: AsyncSession, periodo: date | None = None) -> ParametrosMes:
    periodo = periodo or mano_obra_service.periodo_actual()
    mes = ParametrosMes(periodo=periodo)
    filas = (
        await session.execute(
            select(ParametrosPeriodo)
            .where(ParametrosPeriodo.periodo <= periodo)
            .order_by(ParametrosPeriodo.periodo.desc())
        )
    ).scalars().all()
    for campo in CAMPOS:
        fila = next((f for f in filas if getattr(f, campo) is not None), None)
        if fila is None:
            setattr(mes, campo, POR_DEFECTO[campo])
            mes.copiados.append(campo)
        else:
            setattr(mes, campo, getattr(fila, campo))
            if fila.periodo != periodo:
                mes.copiados.append(campo)
    mes.configurado = any(
        getattr(f, "pct_fabrica") is not None for f in filas
    ) and any(getattr(f, "pct_locales") is not None for f in filas)

    for o in (await session.execute(select(PorcentajeOverride))).scalars().all():
        override = Override(o.pct_fabrica, o.pct_locales)
        if o.producto_id is not None:
            mes.por_producto[o.producto_id] = override
        else:
            mes.por_categoria[o.categoria] = override
    return mes


async def guardar(session: AsyncSession, periodo: date, valores: dict) -> None:
    fila = await session.get(ParametrosPeriodo, periodo)
    if fila is None:
        fila = ParametrosPeriodo(periodo=periodo)
        session.add(fila)
    for campo in CAMPOS:
        setattr(fila, campo, valores.get(campo))
    await session.commit()


async def reemplazar_overrides(session: AsyncSession, overrides: list[dict]) -> None:
    categorias = [o["categoria"] for o in overrides if o.get("categoria")]
    productos = [o["producto_id"] for o in overrides if o.get("producto_id")]
    if len(set(categorias)) != len(categorias) or len(set(productos)) != len(productos):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Hay una categoría o un producto repetido"
        )
    if productos:
        existentes = set(
            (await session.execute(select(Productos.id).where(Productos.id.in_(productos)))).scalars().all()
        )
        if set(productos) - existentes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"No existe el producto {sorted(set(productos) - existentes)}",
            )
    await session.execute(delete(PorcentajeOverride))
    for o in overrides:
        session.add(
            PorcentajeOverride(
                categoria=o.get("categoria"), producto_id=o.get("producto_id"),
                pct_fabrica=o.get("pct_fabrica"), pct_locales=o.get("pct_locales"),
            )
        )
    await session.commit()
