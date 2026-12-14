"""Árbol de costo de un producto, por capas.

Ver openspec/changes/detalle-costo-capas-producto-final/{specs/
costos-detalle-producto/spec.md, design.md} en el repo `panacea-produccion`.

El producto es la capa 0; cada semielaborado que consume, la capa siguiente,
hasta los insumos puros, que son hojas. Solo los nodos de proceso (producto y
semielaborados) suman: cada uno aporta su mano de obra, su CIF y sus insumos
directos, por unidad del producto final. Las hojas repiten el importe de su
insumo para el diagrama, pero no se vuelven a sumar (D2):

    Σ aporte de los nodos de proceso = u_mp + u_empaque + u_mo + u_fab

Un semielaborado que llega por dos caminos aparece una vez por camino (D3).
"""

from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.productos import Productos
from app.services import costeo_contexto, costeo_grafo_service, costeo_service
from app.services.costeo_grafo_service import CostoArticulo
from app.services.costeo_service import CATEGORIA_EMPAQUE

RUBROS = ("insumos", "empaque", "mo", "cif")


def _aporte(insumos=0.0, empaque=0.0, mo=0.0, cif=0.0) -> dict:
    return {
        "insumos": insumos, "empaque": empaque, "mo": mo, "cif": cif,
        "total": insumos + empaque + mo + cif,
    }


def _hoja(componente: dict, capa: int, cantidad_por_unidad: float, importe: float) -> dict:
    empaque = componente["categoria"] == CATEGORIA_EMPAQUE
    return {
        "id": componente["id"],
        "nombre": componente["nombre"],
        "tipo": "INSUMO",
        "naturaleza": "INSUMO",
        "categoria": componente["categoria"],
        "capa": capa,
        "cantidad": componente["cantidad"],
        "cantidad_por_unidad": cantidad_por_unidad,
        "unidad": componente.get("unidad"),
        "propio": None,
        "aporte": _aporte(empaque=importe) if empaque else _aporte(insumos=importe),
        "pendientes": [],
        "hijos": [],
    }


def _pendientes_de(nodos: list[dict]) -> set[str]:
    return {p for nodo in nodos for p in nodo["pendientes"]}


def _nodo(
    costo: CostoArticulo, tipo: str, capa: int, cantidad, unidad, cantidad_por_unidad: float, acumulado: float
) -> dict:
    """`acumulado`: qué parte de un lote de este proceso le corresponde a una
    unidad del producto final. `cantidad`: lo que consumió el padre por lote
    suyo; `cantidad_por_unidad`: lo mismo por unidad del producto final."""
    p = costo.proporcion_conjunta
    hijos: list[dict] = []
    insumos = empaque = 0.0
    for componente in costo.componentes:
        if componente["tipo"] == "INSUMO":
            importe = componente["importe"] * p * acumulado
            cantidad_u = componente["cantidad"] * p * acumulado
            if componente["categoria"] == CATEGORIA_EMPAQUE:
                empaque += importe
            else:
                insumos += importe
            hijos.append(_hoja(componente, capa + 1, cantidad_u, importe))
        else:
            interno: CostoArticulo = componente["costo"]
            factor = componente["cantidad"] / interno.cantidad_buena if interno.cantidad_buena else 0.0
            hijos.append(_nodo(
                interno, "SEMIELABORADO", capa + 1, componente["cantidad"], componente.get("unidad"),
                componente["cantidad"] * p * acumulado, acumulado * p * factor,
            ))

    # Los pendientes que vienen de abajo quedan en el nodo que los causó.
    de_abajo = _pendientes_de([h for h in hijos if h["tipo"] != "INSUMO"])
    return {
        "id": costo.articulo_id,
        "nombre": costo.nombre,
        "tipo": tipo,
        "naturaleza": costo.naturaleza,
        "categoria": None,
        "capa": capa,
        "cantidad": cantidad,
        "cantidad_por_unidad": cantidad_por_unidad,
        "unidad": unidad or costo.unidad_base,
        "propio": {
            "mo": costo.costo_mano_obra, "cif": costo.costo_cif,
            "minutos_mano_obra": costo.minutos_mano_obra, "cantidad_buena": costo.cantidad_buena,
        },
        "aporte": _aporte(insumos, empaque, costo.costo_mano_obra * acumulado, costo.costo_cif * acumulado),
        "pendientes": list(dict.fromkeys(p for p in costo.pendientes if p not in de_abajo)),
        "hijos": hijos,
    }


def arbol_de(costo: CostoArticulo) -> dict:
    """Árbol del costo de un producto costeado por el grafo (design D2)."""
    acumulado = 1 / costo.cantidad_buena if costo.cantidad_buena else 0.0
    return _nodo(costo, "PRODUCTO", 0, None, None, 1.0, acumulado)


def arbol_de_receta(producto_id: int, totales: dict, naturaleza: str | None = None) -> dict:
    """Producto costeado por receta (design D4): la raíz lleva todo el costo
    unitario, y los insumos de la receta son sus hojas en la capa 1."""
    lote = totales.get("lote_produccion") or 1
    hijos = [
        _hoja(
            {"id": None, "nombre": d["insumo_nombre"], "categoria": d.get("categoria") or "MATERIA_PRIMA",
             "cantidad": d["cantidad"], "unidad": None},
            1, d["cantidad"] / lote, d["costo_individual"] / lote,
        )
        for d in totales.get("detalle_costo", [])
    ]
    return {
        "id": producto_id,
        "nombre": totales.get("producto_nombre"),
        "tipo": "PRODUCTO",
        "naturaleza": naturaleza,
        "categoria": None,
        "capa": 0,
        "cantidad": None,
        "cantidad_por_unidad": 1.0,
        "unidad": None,
        "propio": None,
        "aporte": _aporte(
            totales.get("costo_unitario_mp", 0), totales.get("costo_unitario_empaque", 0),
            totales.get("costo_unitario_mo", 0), totales.get("costo_unitario_fab", 0),
        ),
        "pendientes": list(totales.get("pendientes_costeo", [])),
        "hijos": hijos,
    }


def _procesos(nodo: dict):
    if nodo["tipo"] == "INSUMO":
        return
    yield nodo
    for hijo in nodo["hijos"]:
        yield from _procesos(hijo)


def capas_de(arbol: dict) -> list[dict]:
    """Aporte de cada capa por rubro: la suma de sus nodos de proceso, cada
    uno con sus insumos directos."""
    capas: dict[int, dict] = {}
    for nodo in _procesos(arbol):
        fila = capas.setdefault(nodo["capa"], {"capa": nodo["capa"], **_aporte()})
        for rubro in (*RUBROS, "total"):
            fila[rubro] += nodo["aporte"][rubro]
    return [capas[c] for c in sorted(capas)]


def _redondear(nodo: dict) -> dict:
    nodo["aporte"] = {k: round(v, 4) for k, v in nodo["aporte"].items()}
    if nodo["cantidad_por_unidad"] is not None:
        nodo["cantidad_por_unidad"] = round(nodo["cantidad_por_unidad"], 6)
    for hijo in nodo["hijos"]:
        _redondear(hijo)
    return nodo


async def arbol_del_mes(session: AsyncSession, producto_id: int, periodo: date | None) -> dict:
    """Respuesta de la pantalla Detalle de costo por capas (design D5).

    `totales` son los del reporte: la foto si el mes está cerrado. El árbol se
    calcula con el contexto del mes; `diferencia` dice cuánto se aparta de
    ellos (0 salvo redondeo, o si algo cambió después del cierre).
    """
    totales = await costeo_service.get_cost_del_mes(session, producto_id, periodo)
    periodo_mes = totales.get("periodo") or periodo
    por_capas = bool(totales.get("costeo_por_capas"))

    if por_capas:
        contexto = await costeo_contexto.para(session, periodo_mes)
        costo = await costeo_grafo_service.costo_de_articulo(session, producto_id, contexto=contexto)
        arbol = arbol_de(costo)
    else:
        producto = await session.get(Productos, producto_id)
        arbol = arbol_de_receta(producto_id, totales, producto.naturaleza if producto else None)

    capas = capas_de(arbol)
    materia_prima = sum(c["insumos"] for c in capas)
    merma = materia_prima * (totales.get("pct_merma_general") or 0) / 100
    suma = sum(c["total"] for c in capas) + merma

    return {
        "producto_id": producto_id,
        "periodo": periodo_mes,
        "cerrado": bool(totales.get("cerrado")),
        "costeo_por_capas": por_capas,
        "totales": totales,
        "arbol": _redondear(arbol),
        "capas": [{k: (round(v, 4) if k != "capa" else v) for k, v in c.items()} for c in capas],
        "merma_general": round(merma, 4),
        "diferencia": round((totales.get("costo_unitario_fabrica") or 0) - suma, 2),
    }
