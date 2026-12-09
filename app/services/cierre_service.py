"""Cierre mensual de costos (cierre-mensual-costos D5 y D6).

Un mes está abierto hasta que alguien lo cierra. Cerrar guarda una foto del
costo de cada producto con los valores de ese mes; desde entonces el mes se
lee de la foto y su configuración queda de solo lectura. Reabrir descarta la
foto y queda registrado.
"""

from datetime import date, datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cierre import ESTADO_ABIERTO, ESTADO_CERRADO, CierrePeriodo, CierreProducto
from app.services import costeo_contexto, mano_obra_service

MES_CERRADO = "El mes está cerrado: reábralo para modificarlo"

# Componentes del costo de fábrica por unidad: clave de la foto y del cálculo en vivo.
COMPONENTES = {
    "mp": "costo_unitario_mp",
    "empaque": "costo_unitario_empaque",
    "merma": "costo_unitario_merma",
    "mo": "costo_unitario_mo",
    "cif": "costo_unitario_fab",
}


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def anterior(periodo: date) -> date:
    return date(periodo.year - 1, 12, 1) if periodo.month == 1 else date(periodo.year, periodo.month - 1, 1)


async def _fila(session: AsyncSession, periodo: date) -> CierrePeriodo | None:
    return await session.get(CierrePeriodo, periodo)


async def esta_cerrado(session: AsyncSession, periodo: date) -> bool:
    fila = await _fila(session, periodo.replace(day=1))
    return fila is not None and fila.estado == ESTADO_CERRADO


async def exigir_abierto(session: AsyncSession, periodo: date) -> None:
    """Guardia de los PUT de configuración mensual: 409 con el mes cerrado."""
    if await esta_cerrado(session, periodo):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=MES_CERRADO)


async def fotos(session: AsyncSession, periodo: date) -> dict[int, CierreProducto]:
    filas = (
        await session.execute(select(CierreProducto).where(CierreProducto.periodo == periodo))
    ).scalars().all()
    return {f.producto_id: f for f in filas}


async def estado(session: AsyncSession, periodo: date) -> dict:
    fila = await _fila(session, periodo)
    cantidad, con_pendientes = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(func.jsonb_array_length(CierreProducto.pendientes) > 0),
            ).where(CierreProducto.periodo == periodo)
        )
    ).one()
    return {
        "periodo": periodo,
        "estado": fila.estado if fila else ESTADO_ABIERTO,
        "cerrado": bool(fila and fila.estado == ESTADO_CERRADO),
        "cerrado_en": fila.cerrado_en if fila else None,
        "cerrado_por": fila.cerrado_por if fila else None,
        "reabierto_en": fila.reabierto_en if fila else None,
        "reabierto_por": fila.reabierto_por if fila else None,
        "veces_reabierto": fila.veces_reabierto if fila else 0,
        "productos": cantidad,
        "productos_con_pendientes": con_pendientes,
        "es_futuro": periodo > mano_obra_service.periodo_actual(),
    }


def _foto(periodo: date, producto, cost: dict, contexto) -> CierreProducto:
    return CierreProducto(
        periodo=periodo,
        producto_id=producto.id,
        producto_nombre=producto.nombre,
        categoria=producto.categoria,
        **{col: cost[clave] for col, clave in COMPONENTES.items()},
        costo_fabrica=cost["costo_unitario_fabrica"],
        precio_fabrica=cost["precio_fabrica"],
        precio_local_sugerido=cost["precio_local_sugerido"],
        precio_local_sugerido_iva=cost["precio_local_sugerido_iva"],
        pct_fabrica=cost["pct_fabrica"],
        pct_locales=cost["pct_locales"],
        costo_hora_mo=round(contexto.mano_obra.costo_hora, 2),
        tasa_cif_hora=round(contexto.cif.tasa_hora, 2),
        motor="GRAFO" if cost["costeo_por_capas"] else "CLASICO",
        resultado=cost,
        detalle_insumos=cost["detalle_costo"],
        pendientes=cost["pendientes_costeo"],
    )


async def cerrar(session: AsyncSession, periodo: date, usuario_id: int | None) -> dict:
    from app.services import costeo_service

    if periodo > mano_obra_service.periodo_actual():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No se puede cerrar un mes futuro")
    fila = await _fila(session, periodo)
    if fila is not None and fila.estado == ESTADO_CERRADO:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="El mes ya está cerrado")

    contexto = await costeo_contexto.para(session, periodo)
    productos = await costeo_service.productos_del_reporte(session)
    calculados = [
        (p, await costeo_service.get_cost_by_product(session, p.id, contexto=contexto)) for p in productos
    ]

    if fila is None:
        fila = CierrePeriodo(periodo=periodo, veces_reabierto=0)
        session.add(fila)
    fila.estado = ESTADO_CERRADO
    fila.cerrado_en = _ahora()
    fila.cerrado_por = usuario_id
    await session.flush()
    session.add_all(_foto(periodo, p, _a_json(cost), contexto) for p, cost in calculados)
    await session.commit()
    return await estado(session, periodo)


def _a_json(valor):
    """El resultado del costeo, apto para JSONB (las fechas como texto)."""
    if isinstance(valor, dict):
        return {k: _a_json(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_a_json(v) for v in valor]
    if isinstance(valor, (date, datetime)):
        return valor.isoformat()
    return valor


async def reabrir(session: AsyncSession, periodo: date, usuario_id: int | None) -> dict:
    fila = await _fila(session, periodo)
    if fila is None or fila.estado != ESTADO_CERRADO:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="El mes no está cerrado")
    await session.execute(delete(CierreProducto).where(CierreProducto.periodo == periodo))
    fila.estado = ESTADO_ABIERTO
    fila.reabierto_en = _ahora()
    fila.reabierto_por = usuario_id
    fila.veces_reabierto += 1
    await session.commit()
    return await estado(session, periodo)


# ── Resumen (D6) ───────────────────────────────────────────────────────────


async def _componentes_del_mes(session: AsyncSession, periodo: date) -> dict[int, dict]:
    """Componentes por producto: de la foto si el mes está cerrado, si no calculados."""
    from app.services import costeo_service

    if await esta_cerrado(session, periodo):
        return {
            pid: {
                "producto_nombre": f.producto_nombre, "categoria": f.categoria,
                **{c: getattr(f, c) for c in COMPONENTES},
                "costo_fabrica": f.costo_fabrica, "precio_local_sugerido_iva": f.precio_local_sugerido_iva,
                "pendientes": f.pendientes,
            }
            for pid, f in (await fotos(session, periodo)).items()
        }
    contexto = await costeo_contexto.para(session, periodo)
    filas = {}
    for p in await costeo_service.productos_del_reporte(session):
        cost = await costeo_service.get_cost_by_product(session, p.id, contexto=contexto)
        filas[p.id] = {
            "producto_nombre": p.nombre, "categoria": p.categoria,
            **{c: cost[clave] for c, clave in COMPONENTES.items()},
            "costo_fabrica": cost["costo_unitario_fabrica"],
            "precio_local_sugerido_iva": cost["precio_local_sugerido_iva"],
            "pendientes": cost["pendientes_costeo"],
        }
    return filas


def _variacion(actual: float, previo: float | None) -> tuple[float | None, float | None]:
    if previo is None:
        return None, None
    dif = round(actual - previo, 2)
    return dif, (round(dif / previo * 100, 2) if previo else None)


async def resumen(session: AsyncSession, periodo: date) -> dict:
    from app.services import costeo_service

    previo_periodo = anterior(periodo)
    mes = await _componentes_del_mes(session, periodo)
    previo = await _componentes_del_mes(session, previo_periodo)
    locales = await costeo_service.precios_locales(session)

    filas = []
    for pid, f in mes.items():
        p = previo.get(pid)
        dif, dif_pct = _variacion(f["costo_fabrica"], p["costo_fabrica"] if p else None)
        local = locales.get(pid, {})
        filas.append({
            "producto_id": pid,
            **f,
            "costo_fabrica_anterior": p["costo_fabrica"] if p else None,
            "dif": dif,
            "dif_pct": dif_pct,
            **{f"dif_{c}": (round(f[c] - p[c], 2) if p else None) for c in COMPONENTES},
            "precio_va": local.get("precio_va") or None,
            "precio_cp": local.get("precio_cp") or None,
        })
    filas.sort(key=lambda x: x["producto_nombre"])

    total = round(sum(f["costo_fabrica"] for f in filas), 2)
    total_previo = round(sum(f["costo_fabrica_anterior"] or 0 for f in filas), 2)
    return {
        "periodo": periodo,
        "periodo_anterior": previo_periodo,
        "cerrado": await esta_cerrado(session, periodo),
        "anterior_cerrado": await esta_cerrado(session, previo_periodo),
        "total_costo_fabrica": total,
        "total_costo_fabrica_anterior": total_previo,
        "productos": filas,
    }
