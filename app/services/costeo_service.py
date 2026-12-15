from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.productos import Costos, Productos
from app.services import cif_service, costeo_contexto, mano_obra_service, precio_sugerido_service
from app.services.costeo_contexto import ContextoCosteo, PreciosInsumo

CATEGORIA_EMPAQUE = "EMPAQUE"

# Ningún valor de fábrica sale de constantes: la mano de obra viene de
# mano_obra_service (mano-obra-configurable) y los costos indirectos y la
# depreciación de cif_service (cif-y-depreciacion).

# Pendientes que avisan pero no invalidan el costeo por procesos.
PENDIENTES_DE_CONFIGURACION = {
    mano_obra_service.PENDIENTE_SIN_CONFIGURAR,
    cif_service.PENDIENTE_SIN_CONFIGURAR,
}


def _costo_insumo(precios: PreciosInsumo, insumo, cantidad: float, cantidad_lotes: int) -> float:
    """Costo de la línea con el precio unitario del insumo a la fecha de corte; 0 sin presentación.

    La `cantidad` del insumo es stock y no interviene (separar-precio-insumo-del-stock).
    """
    return cantidad * cantidad_lotes * (precios.precio_unitario(insumo) or 0)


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
    contexto: ContextoCosteo | None = None,
) -> dict:
    """`contexto`: el mes ya resuelto (cierre-mensual-costos D2), para no
    consultarlo por cada producto. Sin él, el mes en curso."""
    if contexto is None:
        contexto = await costeo_contexto.para(session)
    mano_obra, cif, parametros = contexto.mano_obra, contexto.cif, contexto.parametros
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

    importes = [_costo_insumo(contexto.precios, d.insumo, d.cantidad, cantidad_lotes) for d in cost_detail]
    pendientes_mp = [
        f"'{d.insumo.nombre}' no tiene presentación: se costea en 0"
        for d in cost_detail
        if contexto.precios.precio_unitario(d.insumo) is None
    ]
    # El empaque suma al costo en un renglón aparte y sin merma general
    # (costo-fabrica-y-precios-sugeridos D3).
    sum_empaque = sum(i for d, i in zip(cost_detail, importes) if d.insumo.categoria == CATEGORIA_EMPAQUE)
    sum_mp = sum(importes) - sum_empaque
    sum_cost = sum(importes)
    # Solo para no dividir por cero en los márgenes de abajo; el detalle usa
    # los importes reales.
    if sum_cost <= 0:
        sum_cost = 1

    precio_sugerido = round(sum_cost / lote_produccion * ((utilidad / 100) + 1), 2)
    margen_utilidad = round(((precio_actual / sum_cost * lote_produccion) - 1) * 100, 2)

    pendientes_config = []
    if not mano_obra.configurado:
        pendientes_config.append(mano_obra_service.PENDIENTE_SIN_CONFIGURAR)
    if not cif.configurado:
        pendientes_config.append(cif_service.PENDIENTE_SIN_CONFIGURAR)

    # Todo por unidad; los importes del lote se derivan al final.
    # tiempo_produccion son minutos de mano de obra por lote: valen la mano de
    # obra y absorben los costos de fábrica (CIF) a la tasa del mes.
    horas_mo_lote = horas_lote = (prod.tiempo_produccion or 0) / 60
    u_mp = sum_mp / lote_produccion
    u_empaque = sum_empaque / lote_produccion
    u_mo = horas_mo_lote * mano_obra.costo_hora / lote_produccion
    u_fab = horas_mo_lote * cif.tasa_hora / lote_produccion

    total_insumos = sum(importes)
    detalle_costo = [
        {
            "insumo_nombre": d.insumo.nombre,
            "categoria": d.insumo.categoria or "MATERIA_PRIMA",
            **_gen_costo_detalle(importe, d.cantidad, cantidad_lotes, total_insumos),
        }
        for d, importe in zip(cost_detail, importes)
    ]
    detalle_costo.sort(key=lambda x: x["porcentaje_del_total"], reverse=True)
    detalle_procesos = None

    # F6 de masa-procesos-y-maquinaria: con el motor del grafo activo, las
    # capas del costo salen del grafo en vez de aplanar todo a insumos. El
    # cálculo viejo queda intacto detrás del mismo flag que el motor de
    # órdenes, para poder volver sin desplegar.
    capas = None
    grafo_ok = False
    bloqueantes: list[str] = []
    if get_settings().motor_grafo:
        from app.services import costeo_grafo_service

        capas = await costeo_grafo_service.costo_de_articulo(
            session, producto_id, contexto=contexto
        )
        # Mano de obra o CIF sin configurar no invalidan el grafo: se costean
        # en 0 y se avisa igual que en el cálculo clásico.
        bloqueantes = [p for p in capas.pendientes if p not in PENDIENTES_DE_CONFIGURACION]
        grafo_ok = bool(not bloqueantes and capas.cantidad_buena)
        if grafo_ok:
            cb = capas.cantidad_buena
            empaque = sum(f["importe"] for f in capas.insumos.values() if f["categoria"] == CATEGORIA_EMPAQUE)
            u_empaque = empaque / cb
            u_mp = (sum(f["importe"] for f in capas.insumos.values()) - empaque) / cb
            # La mano de obra y el CIF de los semielaborados también son mano
            # de obra y CIF del producto, no materia prima.
            u_mo = (capas.costo_mano_obra + capas.mano_obra_anidada) / cb
            u_fab = (capas.costo_cif + capas.cif_anidado) / cb
            horas_mo_lote = round(capas.minutos_mano_obra / 60 / cb * lote_produccion, 4)
            total = (u_mp + u_empaque) * lote_produccion
            # Cada insumo puro, aunque esté dentro de una masa (D4), por lote.
            detalle_costo = [
                {
                    "insumo_nombre": f["nombre"],
                    "categoria": f["categoria"],
                    "cantidad": round(f["cantidad"] / cb * lote_produccion, 4),
                    "costo_individual": round(f["importe"] / cb * lote_produccion, 2),
                    "porcentaje_del_total": round(f["importe"] / cb * lote_produccion / total * 100, 2) if total else 0,
                }
                for f in capas.insumos.values()
            ]
            detalle_costo.sort(key=lambda x: x["porcentaje_del_total"], reverse=True)
            detalle_procesos = capas.detalle

    # ── Costo de fábrica y precios (costo-fabrica-y-precios-sugeridos D3) ──
    u_merma = u_mp * parametros.pct_merma_general / 100
    u_fabrica = u_mp + u_merma + u_empaque + u_mo + u_fab
    pct_fabrica, pct_locales = parametros.porcentajes_de(prod)
    precios = parametros.precios(u_fabrica, pct_fabrica, pct_locales)
    if not parametros.configurado:
        pendientes_config.append(precio_sugerido_service.PENDIENTE_SIN_CONFIGURAR)

    costo_unitario_mp = round(u_mp, 2)
    u_insumos = u_mp + u_empaque

    # Cuántos lotes entran en las horas normales del mes, y la utilidad del
    # mes después de cubrir los costos de fábrica y la depreciación.
    lotes_mensuales = (
        int(round(cif.horas_normales / horas_lote, 6)) if horas_lote and cif.horas_normales else 0
    )
    venta_estimada_mensual = round(lote_produccion * lotes_mensuales * precio_actual, 2)
    costo_estimado_mensual = round(lote_produccion * lotes_mensuales * u_insumos, 2)
    prod_utilidad_mensual = round(venta_estimada_mensual - costo_estimado_mensual, 2)
    total_utilidad_mensual = round(prod_utilidad_mensual - cif.total, 2)
    base_mensual = costo_estimado_mensual + cif.total
    utilidad_mensual = round(((venta_estimada_mensual / base_mensual) - 1) * 100, 2) if base_mensual else 0

    if capas is not None and grafo_ok:
        pendientes = [p for p in capas.pendientes if p not in PENDIENTES_DE_CONFIGURACION] + pendientes_config
    else:
        pendientes = pendientes_mp + bloqueantes + pendientes_config

    resultado = {
        "producto_nombre": prod.nombre,
        "categoria": prod.categoria,
        "lote_produccion": lote_produccion,
        "tiempo_produccion": prod.tiempo_produccion,
        # Horas de mano de obra del lote y tasa CIF del mes con la que se
        # valuó `costo_lote_fab` (cif-y-depreciacion).
        "horas_mo_lote": round(horas_mo_lote, 4),
        "tasa_cif_hora": round(cif.tasa_hora, 2),
        "costeo_por_capas": bool(capas is not None and grafo_ok),
        "pendientes_costeo": pendientes,
        "utilidad": utilidad,
        "precio_actual": precio_actual,
        "precio_sugerido": round(precio_sugerido, 2),
        # Por unidad, sin IVA. `costo_unitario_mp` es solo materia prima.
        "costo_unitario_mp": costo_unitario_mp,
        "costo_unitario_empaque": round(u_empaque, 2),
        "costo_unitario_merma": round(u_merma, 2),
        "costo_unitario_mo": round(u_mo, 2),
        "costo_unitario_fab": round(u_fab, 2),
        "costo_unitario_fabrica": round(u_fabrica, 2),
        "pct_merma_general": parametros.pct_merma_general,
        "pct_fabrica": pct_fabrica,
        "pct_locales": pct_locales,
        "pct_iva": parametros.pct_iva,
        **precios,
        "costo_lote_mp": round(u_mp * lote_produccion, 2),
        "costo_lote_empaque": round(u_empaque * lote_produccion, 2),
        "costo_lote_mo": round(u_mo * lote_produccion, 2),
        "costo_lote_fab": round(u_fab * lote_produccion, 2),
        "costo_lote_fabrica": round(u_fabrica * lote_produccion, 2),
        "venta_estimada_lote": round(precio_actual * lote_produccion, 2),
        "margen_utilidad": margen_utilidad,
        "utilidad_del_lote": round((precio_actual - u_insumos) * lote_produccion, 2),
        "venta_estimada_mensual": venta_estimada_mensual,
        "costo_estimado_mensual": costo_estimado_mensual,
        "prod_utilidad_mensual": prod_utilidad_mensual,
        "total_utilidad_mensual": total_utilidad_mensual,
        "utilidad_mensual": utilidad_mensual,
        "lotes_mensuales": lotes_mensuales,
        "detalle_costo": detalle_costo,
    }
    if detalle_procesos is not None:
        # El detalle por línea del proceso (con el semielaborado como renglón).
        resultado["detalle_procesos"] = detalle_procesos
    return resultado


async def get_all_cost(
    session: AsyncSession,
    cantidad_lotes: int | None = None,
    lote_produccion: int | None = None,
    utilidad: float | None = None,
    precio_actual: float | None = None,
) -> list[dict]:
    result = await session.execute(select(Productos))
    productos = result.scalars().all()
    contexto = await costeo_contexto.para(session)

    summaries = []
    for producto in productos:
        if producto.lote_produccion <= 1:
            continue
        cost = await get_cost_by_product(
            session, producto.id, cantidad_lotes, lote_produccion, utilidad, precio_actual,
            contexto=contexto,
        )
        cost.pop("detalle_costo")
        summaries.append({"producto_id": producto.id, **cost})

    summaries.sort(key=lambda x: x["producto_nombre"])
    return summaries


async def get_precio_productos(
    session: AsyncSession, mes: int | None = None, periodo: date | None = None
) -> list[dict]:
    """`periodo` fija el plan y el costo (cierre-mensual-costos D7). `mes` solo,
    como antes: ese mes del año en curso."""
    if periodo is None:
        hoy = mano_obra_service.hoy()
        periodo = date(hoy.year, mes or hoy.month, 1)
    anio, mes = periodo.year, periodo.month

    stmt = text(
        """
        with t as (
        select p.id as producto_id,
               p.prioridad as prioridad,
               p.nombre as producto_nombre,
               p.naturaleza as naturaleza,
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
                   and extract(year from pl.fecha) = :anio
                   and extract(month from pl.fecha) = :mes), 0) as plan,
                p.precio_actual
           from costos_productos p
          where p.habilitado = true
            and p.is_producto = true
        )
        select producto_id,
               producto_nombre,
               naturaleza,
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
    result = await session.execute(stmt, {"mes": mes, "anio": anio})
    data = [dict(row) for row in result.mappings().all()]
    costeador = await Costeador.del_mes(session, periodo)

    for prod in data:
        cost = await costeador.costo(prod["producto_id"])
        if cost is None:
            continue
        prod["cerrado"] = costeador.cerrado
        prod["costo_unitario_mp"] = cost["costo_unitario_mp"]
        prod["costo_unitario_mo"] = cost["costo_unitario_mo"]
        # Un solo costo de fábrica: el CIF absorbido por horas de mano de obra
        # (cif-y-depreciacion). Antes se repartían 15.000.000 fijos.
        prod["costo_unitario_fab_new"] = cost["costo_unitario_fab"]
        prod["costo_unitario_fab"] = cost["costo_unitario_fab"]
        prod["costo_total"] = prod["costo_unitario_mp"] + prod["costo_unitario_fab"]
        # Costo de fábrica completo (con empaque y merma) y precios con los
        # porcentajes configurados, en lugar de ÷ 0,70 y ÷ 0,60
        # (costo-fabrica-y-precios-sugeridos D5).
        prod["costo_total_new"] = cost["costo_unitario_fabrica"]
        prod["precio_sugerido"] = cost["precio_fabrica"]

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

        if prod["precio_sugerido"] and prod["costo_total_new"] > 0:
            prod["porcentaje_sugerido"] = round(((prod["precio_sugerido"] / prod["costo_total_new"]) - 1) * 100, 2)
            prod["ganancia_sugerido"] = round(prod["precio_sugerido"] - prod["costo_total_new"], 2) or 0
        else:
            prod["precio_sugerido"] = 0
            prod["porcentaje_sugerido"] = 0
            prod["ganancia_sugerido"] = 0

        prod["ganancia_fab"] = round(prod.get("plan", 0) * prod["ganancia_va"] * 0.8, 2) if prod["ganancia_va"] else 0
        prod["ganancia_fab_new"] = round(prod.get("plan", 0) * prod["ganancia_sugerido"] * 0.8, 2) if prod["ganancia_sugerido"] else 0
        prod["precio_sugerido_final"] = cost["precio_local_sugerido_iva"] if prod["precio_sugerido"] > 0 else 0.00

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
    # Sin foto en un mes cerrado (producto dado de alta después) no hay costo.
    return [prod for prod in data if "cerrado" in prod]


_PRECIOS_LOCALES = text(
    """
    select p.id as producto_id,
           (select af.precio
              from costos_productosref cp
              join articulos_final af
                on cp.ref_id::int = af.idarticulo and af.idarticulo < 2000 and af.activo = 1
             where cp.producto_id = p.id
             order by af.idarticulo
             limit 1)::float as precio_va,
           (select af.precio
              from costos_productosref cp
              join articulos_final af
                on cp.ref_id::int = af.idarticulo and af.idarticulo >= 2000 and af.activo = 1
             where cp.producto_id = p.id
             order by af.idarticulo
             limit 1)::float as precio_cp
      from costos_productos p
     where p.habilitado = true
       and p.is_producto = true
    """
)


def _diferencia_pct(precio: float | None, sugerido: float) -> float | None:
    if not precio or not sugerido:
        return None
    return round((precio / sugerido - 1) * 100, 2)


async def precios_locales(session: AsyncSession) -> dict[int, dict]:
    """Precio VA y CP actuales (con IVA) de cada producto habilitado."""
    return {r["producto_id"]: dict(r) for r in (await session.execute(_PRECIOS_LOCALES)).mappings().all()}


async def productos_del_reporte(session: AsyncSession) -> list[Productos]:
    """Los productos de Precios sugeridos y del cierre: habilitados, vendibles y con lote."""
    return (
        await session.execute(
            select(Productos)
            .where(Productos.habilitado.is_(True), Productos.is_producto.is_(True), Productos.lote_produccion > 0)
            .order_by(Productos.prioridad, Productos.nombre)
        )
    ).scalars().all()


class Costeador:
    """Costo de cada producto en un mes (cierre-mensual-costos D5).

    Con el mes cerrado devuelve la foto; un producto sin foto (dado de alta
    después del cierre) no tiene costo en ese mes. Con el mes abierto calcula
    con el contexto del mes, resuelto una sola vez.
    """

    def __init__(self, session, periodo, contexto=None, fotos=None):
        self.session, self.periodo, self.contexto, self.fotos = session, periodo, contexto, fotos

    @property
    def cerrado(self) -> bool:
        return self.fotos is not None

    @classmethod
    async def del_mes(cls, session: AsyncSession, periodo: date | None = None) -> "Costeador":
        from app.services import cierre_service

        periodo = (periodo or mano_obra_service.periodo_actual()).replace(day=1)
        if await cierre_service.esta_cerrado(session, periodo):
            return cls(session, periodo, fotos=await cierre_service.fotos(session, periodo))
        return cls(session, periodo, contexto=await costeo_contexto.para(session, periodo))

    async def costo(self, producto_id: int) -> dict | None:
        if self.fotos is not None:
            foto = self.fotos.get(producto_id)
            return {**foto.resultado, "cerrado": True, "periodo": self.periodo} if foto else None
        cost = await get_cost_by_product(self.session, producto_id, contexto=self.contexto)
        return {**cost, "cerrado": False, "periodo": self.periodo}


async def get_cost_del_mes(
    session: AsyncSession, producto_id: int, periodo: date | None, **ajustes
) -> dict:
    """Detalle de un producto en un mes. Un mes cerrado devuelve la foto con las
    mismas claves que el cálculo en vivo, salvo que se pidan lotes o precios
    distintos, que se calculan con el contexto del mes."""
    costeador = await Costeador.del_mes(session, periodo)
    if costeador.cerrado and not any(v is not None for v in ajustes.values()):
        foto = await costeador.costo(producto_id)
        if foto is not None:
            return foto
    contexto = costeador.contexto or await costeo_contexto.para(session, costeador.periodo)
    cost = await get_cost_by_product(session, producto_id, contexto=contexto, **ajustes)
    return {**cost, "cerrado": False, "periodo": costeador.periodo}


async def get_precios_sugeridos(session: AsyncSession, periodo: date | None = None) -> list[dict]:
    """Reporte Precios sugeridos (costo-fabrica-y-precios-sugeridos D5).

    Mano de obra, CIF y parámetros se resuelven una sola vez para todos los
    productos; con el mes cerrado, la foto (cierre-mensual-costos). Los precios
    de los locales (`articulos_final`) son con IVA, así que se comparan contra
    el sugerido con IVA.
    """
    locales = await precios_locales(session)
    productos = [p for p in await productos_del_reporte(session) if p.id in locales]
    costeador = await Costeador.del_mes(session, periodo)

    filas = []
    for producto in productos:
        cost = await costeador.costo(producto.id)
        if cost is None:
            continue
        sugerido = cost["precio_local_sugerido_iva"]
        precio_va = locales[producto.id]["precio_va"] or None
        precio_cp = locales[producto.id]["precio_cp"] or None
        filas.append({
            "producto_id": producto.id,
            "producto_nombre": producto.nombre,
            "categoria": producto.categoria,
            # Para filtrar los intermedios en pantalla, sin sacarlos del
            # cierre (detalle-costo-capas-producto-final D6).
            "naturaleza": producto.naturaleza,
            **{k: cost[k] for k in (
                "costo_unitario_mp", "costo_unitario_empaque", "costo_unitario_merma",
                "costo_unitario_mo", "costo_unitario_fab", "costo_unitario_fabrica",
                "pct_fabrica", "pct_locales", "precio_fabrica",
                "precio_local_sugerido", "precio_local_sugerido_iva",
            )},
            "precio_va": precio_va,
            "precio_cp": precio_cp,
            "dif_va_pct": _diferencia_pct(precio_va, sugerido),
            "dif_cp_pct": _diferencia_pct(precio_cp, sugerido),
            "debajo_sugerido": any(p is not None and p < sugerido for p in (precio_va, precio_cp)),
            "pendientes": cost["pendientes_costeo"],
            "cerrado": costeador.cerrado,
        })
    return filas
