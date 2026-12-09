from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.productos import Costos, Productos
from app.services import cif_service, mano_obra_service
from app.services.cif_service import CifMes
from app.services.mano_obra_service import ManoObraMes

# Ningún valor de fábrica sale de constantes: la mano de obra viene de
# mano_obra_service (mano-obra-configurable) y los costos indirectos y la
# depreciación de cif_service (cif-y-depreciacion).

# Pendientes que avisan pero no invalidan el costeo por procesos.
PENDIENTES_DE_CONFIGURACION = {
    mano_obra_service.PENDIENTE_SIN_CONFIGURAR,
    cif_service.PENDIENTE_SIN_CONFIGURAR,
}


def _costo_insumo(insumo, cantidad: float, cantidad_lotes: int) -> float:
    """Costo de la línea con el precio unitario del insumo; 0 sin presentación.

    La `cantidad` del insumo es stock y no interviene (separar-precio-insumo-del-stock).
    """
    return cantidad * cantidad_lotes * (insumo.precio_unitario or 0)


def _gen_costo_detalle(importe: float, cantidad: float, cantidad_lotes: int, costo_total: float) -> dict:
    return {
        "cantidad": cantidad * cantidad_lotes,
        "costo_individual": round(importe, 2),
        "porcentaje_del_total": round(importe / costo_total * 100, 2) if costo_total else 0,
    }


async def get_cost_by_product(
    session: AsyncSession,
    producto_id: int,
    cantidad_lotes: int | None = None,
    lote_produccion: int | None = None,
    utilidad: float | None = None,
    precio_actual: float | None = None,
    mano_obra: ManoObraMes | None = None,
    cif: CifMes | None = None,
) -> dict:
    """`mano_obra` y `cif`: el mes ya resuelto, para no consultarlo por cada producto."""
    prod = await session.get(Productos, producto_id)
    if prod is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Producto not found")

    # Costos.insumo is lazy="joined", so this already eager-loads via a JOIN.
    result = await session.execute(select(Costos).where(Costos.producto_id == producto_id))
    cost_detail = result.scalars().all()

    cantidad_lotes = cantidad_lotes or 1
    lote_produccion = (lote_produccion if lote_produccion is not None else prod.lote_produccion) * cantidad_lotes
    utilidad = utilidad if utilidad is not None else prod.utilidad
    precio_actual = precio_actual if precio_actual is not None else prod.precio_actual

    importes = [_costo_insumo(d.insumo, d.cantidad, cantidad_lotes) for d in cost_detail]
    pendientes_mp = [
        f"'{d.insumo.nombre}' no tiene presentación: se costea en 0"
        for d in cost_detail
        if d.insumo.precio_unitario is None
    ]
    sum_cost = sum(importes)
    # Solo para no dividir por cero en los márgenes de abajo; el detalle usa
    # los importes reales.
    if sum_cost <= 0:
        sum_cost = 1

    precio_sugerido = round(sum_cost / lote_produccion * ((utilidad / 100) + 1), 2)
    costo_unitario_mp = round(sum_cost / lote_produccion, 2)
    margen_utilidad = round(((precio_actual / sum_cost * lote_produccion) - 1) * 100, 2)

    if mano_obra is None:
        mano_obra = await mano_obra_service.resolver(session)
    if cif is None:
        cif = await cif_service.resolver(session, mano_obra=mano_obra)
    pendientes_config = []
    if not mano_obra.configurado:
        pendientes_config.append(mano_obra_service.PENDIENTE_SIN_CONFIGURAR)
    if not cif.configurado:
        pendientes_config.append(cif_service.PENDIENTE_SIN_CONFIGURAR)

    # Cuántos lotes entran en las horas normales del mes, y la utilidad del
    # mes después de cubrir los costos de fábrica y la depreciación.
    lotes_mensuales = (
        int(cif.horas_normales / prod.tiempo_produccion) if prod.tiempo_produccion and cif.horas_normales else 0
    )
    venta_estimada_mensual = round(lote_produccion * lotes_mensuales * precio_actual, 2)
    costo_estimado_mensual = round(lote_produccion * lotes_mensuales * costo_unitario_mp, 2)
    prod_utilidad_mensual = round(venta_estimada_mensual - costo_estimado_mensual, 2)
    total_utilidad_mensual = round(prod_utilidad_mensual - cif.total, 2)
    base_mensual = costo_estimado_mensual + cif.total
    utilidad_mensual = round(((venta_estimada_mensual / base_mensual) - 1) * 100, 2) if base_mensual else 0

    # tiempo_produccion son horas de mano de obra por lote: valen la mano de
    # obra y absorben los costos de fábrica (CIF) a la tasa del mes.
    horas_mo_lote = prod.tiempo_produccion
    costo_mo = horas_mo_lote * mano_obra.costo_hora
    costo_fab = horas_mo_lote * cif.tasa_hora

    detalle_costo = [
        {"insumo_nombre": d.insumo.nombre, **_gen_costo_detalle(importe, d.cantidad, cantidad_lotes, sum(importes))}
        for d, importe in zip(cost_detail, importes)
    ]
    detalle_costo.sort(key=lambda x: x["porcentaje_del_total"], reverse=True)

    # F6 de masa-procesos-y-maquinaria: con el motor del grafo activo, las tres
    # capas del costo salen del grafo en vez de aplanar todo a insumos, y el
    # semielaborado entra ya calculado. El cálculo viejo queda intacto detrás
    # del mismo flag que el motor de órdenes, para poder volver sin desplegar.
    capas = None
    grafo_ok = False
    bloqueantes: list[str] = []
    if get_settings().motor_grafo:
        from app.services import costeo_grafo_service

        capas = await costeo_grafo_service.costo_de_articulo(
            session, producto_id, mano_obra=mano_obra, cif=cif
        )
        # Mano de obra o CIF sin configurar no invalidan el grafo: se costean
        # en 0 y se avisa igual que en el cálculo clásico.
        bloqueantes = [p for p in capas.pendientes if p not in PENDIENTES_DE_CONFIGURACION]
        grafo_ok = not bloqueantes and capas.cantidad_buena
        if grafo_ok:
            costo_unitario_mp = round(capas.costo_insumos / capas.cantidad_buena, 2)
            costo_mo = capas.costo_mano_obra
            costo_fab = capas.costo_cif
            horas_mo_lote = round(capas.minutos_mano_obra / 60, 4)
            detalle_costo = [
                {
                    "insumo_nombre": d["nombre"],
                    "cantidad": d["cantidad"],
                    "costo_individual": d["importe"],
                    "porcentaje_del_total": (
                        round(d["importe"] / capas.costo_total * 100, 2) if capas.costo_total else 0
                    ),
                    "tipo": d["tipo"],
                }
                for d in capas.detalle
            ]
            detalle_costo.sort(key=lambda x: x["porcentaje_del_total"], reverse=True)

    return {
        "producto_nombre": prod.nombre,
        "lote_produccion": lote_produccion,
        "tiempo_produccion": prod.tiempo_produccion,
        # Horas de mano de obra del lote y tasa CIF del mes con la que se
        # valuó `costo_lote_fab` (cif-y-depreciacion).
        "horas_mo_lote": horas_mo_lote,
        "tasa_cif_hora": round(cif.tasa_hora, 2),
        "costeo_por_capas": bool(capas is not None and grafo_ok),
        # Si el grafo costeó, sus pendientes son los que valen; si no, se suman
        # los del cálculo clásico (insumos sin presentación) a los del grafo.
        "pendientes_costeo": (
            capas.pendientes
            if capas is not None and grafo_ok
            else pendientes_mp + (bloqueantes if capas else []) + pendientes_config
        ),
        "utilidad": utilidad,
        "precio_actual": precio_actual,
        "precio_sugerido": round(precio_sugerido, 2),
        "costo_unitario_mp": costo_unitario_mp,
        "costo_unitario_mo": round(costo_mo / lote_produccion, 2),
        "costo_unitario_fab": round(costo_fab / lote_produccion, 2),
        "costo_lote_mp": round(costo_unitario_mp * lote_produccion, 2),
        "costo_lote_mo": round(costo_mo, 2),
        "costo_lote_fab": round(costo_fab, 2),
        "venta_estimada_lote": round(precio_actual * lote_produccion, 2),
        "margen_utilidad": margen_utilidad,
        "utilidad_del_lote": round((precio_actual * lote_produccion) - (costo_unitario_mp * lote_produccion), 2),
        "venta_estimada_mensual": venta_estimada_mensual,
        "costo_estimado_mensual": costo_estimado_mensual,
        "prod_utilidad_mensual": prod_utilidad_mensual,
        "total_utilidad_mensual": total_utilidad_mensual,
        "utilidad_mensual": utilidad_mensual,
        "lotes_mensuales": lotes_mensuales,
        "detalle_costo": detalle_costo,
    }


async def get_all_cost(
    session: AsyncSession,
    cantidad_lotes: int | None = None,
    lote_produccion: int | None = None,
    utilidad: float | None = None,
    precio_actual: float | None = None,
) -> list[dict]:
    result = await session.execute(select(Productos))
    productos = result.scalars().all()
    mano_obra = await mano_obra_service.resolver(session)
    cif = await cif_service.resolver(session, mano_obra=mano_obra)

    summaries = []
    for producto in productos:
        if producto.lote_produccion <= 1:
            continue
        cost = await get_cost_by_product(
            session, producto.id, cantidad_lotes, lote_produccion, utilidad, precio_actual, mano_obra=mano_obra, cif=cif
        )
        cost.pop("detalle_costo")
        summaries.append({"producto_id": producto.id, **cost})

    summaries.sort(key=lambda x: x["producto_nombre"])
    return summaries


async def get_precio_productos(session: AsyncSession, mes: int | None = None) -> list[dict]:
    mes = mes or datetime.now().month

    stmt = text(
        """
        with t as (
        select p.id as producto_id,
               p.prioridad as prioridad,
               p.nombre as producto_nombre,
               (select af.nombre
                 from costos_productosref cp
                    join articulos_final af
                      on cp.ref_id::int = af.idarticulo
                     and af.idarticulo < 2000
                     and af.activo = 1
                where cp.producto_id = p.id
                order by af.idarticulo
                limit 1) as articulo_va,
                (select af.nombre
                 from costos_productosref cp
                    join articulos_final af
                      on cp.ref_id::int = af.idarticulo
                     and af.idarticulo >= 2000
                     and af.activo = 1
                where cp.producto_id = p.id
                order by af.idarticulo
                limit 1) as articulo_cp,
                (select af.precio
                 from costos_productosref cp
                    join articulos_final af
                      on cp.ref_id::int = af.idarticulo
                     and af.idarticulo < 2000
                     and af.activo = 1
                where cp.producto_id = p.id
                order by af.idarticulo
                limit 1)::float as precio_va,
                (select af.precio
                 from costos_productosref cp
                    join articulos_final af
                      on cp.ref_id::int = af.idarticulo
                     and af.idarticulo >= 2000
                     and af.activo = 1
                where cp.producto_id = p.id
                order by af.idarticulo
                limit 1)::float as precio_cp,
                coalesce((select corregido
                  from costos_planificacion pl
                 where pl.producto_id = p.id
                   and extract(year from pl.fecha) = extract(year from current_date)
                   and extract(month from pl.fecha) = :mes), 0) as plan,
                p.precio_actual
           from costos_productos p
          where p.habilitado = true
            and p.is_producto = true
        )
        select producto_id,
               producto_nombre,
               articulo_va,
               articulo_cp,
               case
                when precio_va = 0 then precio_actual
                else precio_va
               end as precio_va,
               case
                when precio_cp = 0 then precio_actual
                else precio_cp
               end as precio_cp,
               plan
         from t
        order by prioridad, producto_nombre
        """
    )
    result = await session.execute(stmt, {"mes": mes})
    data = [dict(row) for row in result.mappings().all()]
    mano_obra = await mano_obra_service.resolver(session)
    cif = await cif_service.resolver(session, mano_obra=mano_obra)

    for prod in data:
        cost = await get_cost_by_product(session, prod["producto_id"], mano_obra=mano_obra, cif=cif)
        prod["costo_unitario_mp"] = cost["costo_unitario_mp"]
        prod["costo_unitario_mo"] = cost["costo_unitario_mo"]
        # Un solo costo de fábrica: el CIF absorbido por horas de mano de obra
        # (cif-y-depreciacion). Antes se repartían 15.000.000 fijos.
        prod["costo_unitario_fab_new"] = cost["costo_unitario_fab"]
        prod["costo_unitario_fab"] = cost["costo_unitario_fab"]
        prod["costo_total"] = prod["costo_unitario_mp"] + prod["costo_unitario_fab"]
        prod["costo_total_new"] = round(prod["costo_unitario_mp"] + prod["costo_unitario_mo"] + prod["costo_unitario_fab_new"], 2)
        prod["precio_sugerido"] = round(prod["costo_total_new"] / 0.70, 2) if prod["costo_total_new"] > 0 else 0.00

        if prod["precio_va"] and prod["costo_total"] > 0:
            prod["porcentaje_va"] = round(((prod["precio_va"] / prod["costo_total"]) - 1) * 100, 2)
            prod["ganancia_va"] = round(prod["precio_va"] - prod["costo_total"], 2) or 0
        else:
            prod["precio_va"] = 0
            prod["porcentaje_va"] = None
            prod["ganancia_va"] = 0

        if prod["precio_cp"] and prod["costo_total"] > 0:
            prod["porcentaje_cp"] = round(((prod["precio_cp"] / prod["costo_total"]) - 1) * 100, 2)
            prod["ganancia_cp"] = round(prod["precio_cp"] - prod["costo_total"], 2) or 0
        else:
            prod["precio_cp"] = 0
            prod["porcentaje_cp"] = None
            prod["ganancia_cp"] = 0

        if prod["precio_sugerido"] and prod["costo_total"] > 0:
            prod["porcentaje_sugerido"] = round(((prod["precio_sugerido"] / prod["costo_total_new"]) - 1) * 100, 2)
            prod["ganancia_sugerido"] = round(prod["precio_sugerido"] - prod["costo_total_new"], 2) or 0
        else:
            prod["precio_sugerido"] = 0
            prod["porcentaje_sugerido"] = 0
            prod["ganancia_sugerido"] = 0

        prod["ganancia_fab"] = round(prod.get("plan", 0) * prod["ganancia_va"] * 0.8, 2) if prod["ganancia_va"] else 0
        prod["ganancia_fab_new"] = round(prod.get("plan", 0) * prod["ganancia_sugerido"] * 0.8, 2) if prod["ganancia_sugerido"] else 0
        prod["precio_sugerido_final"] = round(prod["precio_sugerido"] / 0.60, 2) if prod["precio_sugerido"] > 0 else 0.00

    ganancia_total_fab = sum(int(d.get("ganancia_fab") or 0) for d in data)
    ganancia_total_fab_new = sum(int(d.get("ganancia_fab_new") or 0) for d in data)

    data.append(
        {
            "producto_id": 0,
            "producto_nombre": "TOTALES",
            "precio_va": 0,
            "precio_cp": 0,
            "precio_sugerido": 0,
            "precio_sugerido_final": 0,
            "costo_unitario_mp": 0,
            "costo_unitario_fab": 0,
            "costo_unitario_mo": 0,
            "costo_unitario_fab_new": 0,
            "costo_total": 0,
            "costo_total_new": 0,
            "porcentaje_va": 0,
            "ganancia_va": 0,
            "porcentaje_cp": 0,
            "ganancia_cp": 0,
            "ganancia_fab": ganancia_total_fab,
            "ganancia_fab_new": ganancia_total_fab_new,
        }
    )
    return data
