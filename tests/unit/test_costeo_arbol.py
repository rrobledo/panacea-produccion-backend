"""detalle-costo-capas-producto-final: árbol de costo por capas y naturaleza
en los reportes de precios.

Ver openspec/changes/detalle-costo-capas-producto-final/{specs/
costos-detalle-producto/spec.md, design.md} en el repo `panacea-produccion`.
"""

from datetime import date

import pytest

from app.config import get_settings
from app.models.cif import ParametrosPeriodo
from app.models.insumos import Insumos
from app.models.procesos import Proceso, ProcesoLinea
from app.models.productos import Costos, Productos
from app.services import cierre_service, costeo_arbol_service, costeo_grafo_service, costeo_service, mano_obra_service
from tests.unit.mano_obra_helpers import configurar_mano_obra

NOV = date(2026, 11, 1)
DIC = date(2026, 12, 1)


@pytest.fixture(autouse=True)
def _hoy(monkeypatch):
    monkeypatch.setattr(mano_obra_service, "hoy", lambda: date(2026, 12, 9))


@pytest.fixture
def motor_grafo(monkeypatch):
    monkeypatch.setattr(get_settings(), "motor_grafo", True)


async def _producto(session, **overrides):
    datos = dict(
        codigo="P1", categoria="PANADERIA", nombre="Pan", utilidad=30, precio_actual=1000,
        unidad_medida="UN", lote_produccion=1, tiempo_produccion=0, responsable="Panaderia",
        is_producto=True, habilitado=True, prioridad=10, naturaleza="TERMINADO",
    )
    datos.update(overrides)
    producto = Productos(**datos)
    session.add(producto)
    await session.commit()
    return producto


async def _semi(session, codigo, nombre, **overrides):
    return await _producto(session, codigo=codigo, nombre=nombre, naturaleza="SEMIELABORADO",
                           unidad_base="KG", is_producto=False, **overrides)


async def _insumo(session, nombre, precio_kg, categoria="MATERIA_PRIMA"):
    insumo = Insumos(nombre=nombre, unidad_medida="KG", cantidad=0, precio=precio_kg,
                     presentacion_cantidad=1, categoria=categoria)
    session.add(insumo)
    await session.flush()
    return insumo


async def _proceso(session, codigo, lote, lineas):
    proceso = Proceso(
        codigo=codigo, version=1, nombre=codigo, tipo="ELABORACION", responsable="Panaderia",
        lote_referencia=lote, lote_unidad="KG", minutos_setup=0, vigente_desde=date(2026, 1, 1),
    )
    session.add(proceso)
    await session.flush()
    session.add_all(ProcesoLinea(proceso_id=proceso.id, orden=i, **linea) for i, linea in enumerate(lineas))
    await session.commit()


async def _medialuna(session):
    """Masa (capa 1) de manteca y harina, con 60 minutos de amasado; la
    medialuna (capa 0) consume 0,045 kg de masa, una bolsa y 3 minutos."""
    manteca = await _insumo(session, "Manteca", 8000)
    harina = await _insumo(session, "Harina", 1000)
    bolsa = await _insumo(session, "Bolsa", 10, "EMPAQUE")
    masa = await _semi(session, "M", "Masa")
    medialuna = await _producto(session, codigo="ML", nombre="Medialuna")
    await _proceso(session, "ELAB-M", 10, [
        dict(rol="ENTRADA", insumo_id=manteca.id, cantidad=2, unidad="KG", minutos_directos=60),
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=8, unidad="KG"),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=9.5, unidad="KG"),
    ])
    await _proceso(session, "FORM-ML", 1, [
        dict(rol="ENTRADA", producto_id=masa.id, cantidad=0.045, unidad="KG", minutos_directos=3),
        dict(rol="ENTRADA", insumo_id=bolsa.id, cantidad=1, unidad="UN"),
        dict(rol="SALIDA", producto_id=medialuna.id, cantidad=1, unidad="UN"),
    ])
    await configurar_mano_obra(session, costo_hora=1000)
    return medialuna


def _procesos(nodo):
    if nodo["tipo"] == "INSUMO":
        return []
    return [nodo] + [n for h in nodo["hijos"] for n in _procesos(h)]


def _suma_aportes(arbol):
    return sum(n["aporte"]["total"] for n in _procesos(arbol))


# ── Árbol ──────────────────────────────────────────────────────────────────

async def test_producto_de_dos_capas(session):
    medialuna = await _medialuna(session)

    costo = await costeo_grafo_service.costo_de_articulo(session, medialuna.id)
    arbol = costeo_arbol_service.arbol_de(costo)

    assert arbol["capa"] == 0 and arbol["tipo"] == "PRODUCTO"
    masa = next(h for h in arbol["hijos"] if h["tipo"] == "SEMIELABORADO")
    assert masa["capa"] == 1 and masa["cantidad"] == 0.045 and masa["naturaleza"] == "SEMIELABORADO"
    assert {h["nombre"]: h["capa"] for h in masa["hijos"]} == {"Manteca": 2, "Harina": 2}
    bolsa = next(h for h in arbol["hijos"] if h["tipo"] == "INSUMO")
    assert bolsa["capa"] == 1 and bolsa["aporte"]["empaque"] == 10

    # Manteca: 16.000 de 9,5 kg, de los que la medialuna usa 0,045.
    manteca = next(h for h in masa["hijos"] if h["nombre"] == "Manteca")
    assert round(manteca["aporte"]["total"], 2) == round(16000 * 0.045 / 9.5, 2)
    # La masa aporta sus insumos y su amasado; la medialuna, su bolsa y sus 3 minutos.
    assert round(masa["aporte"]["mo"], 6) == round(1000 * 0.045 / 9.5, 6)
    assert round(arbol["aporte"]["mo"], 6) == round(1000 * 3 / 60, 6)
    assert round(_suma_aportes(arbol), 6) == round(costo.costo_unitario, 6)


async def test_masa_compartida_aparece_por_cada_camino(session):
    harina = await _insumo(session, "Harina", 1000)
    masa = await _semi(session, "M", "Masa")
    relleno = await _semi(session, "R", "Base rellena")
    cubierta = await _semi(session, "C", "Base cubierta")
    torta = await _producto(session, codigo="T", nombre="Torta")
    await _proceso(session, "ELAB-M", 10, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=10, unidad="KG", minutos_directos=30),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=10, unidad="KG"),
    ])
    await _proceso(session, "ELAB-R", 2, [
        dict(rol="ENTRADA", producto_id=masa.id, cantidad=2, unidad="KG"),
        dict(rol="SALIDA", producto_id=relleno.id, cantidad=2, unidad="KG"),
    ])
    await _proceso(session, "ELAB-C", 1, [
        dict(rol="ENTRADA", producto_id=masa.id, cantidad=1, unidad="KG", minutos_directos=10),
        dict(rol="SALIDA", producto_id=cubierta.id, cantidad=1, unidad="KG"),
    ])
    await _proceso(session, "ARM-T", 1, [
        dict(rol="ENTRADA", producto_id=relleno.id, cantidad=0.5, unidad="KG"),
        dict(rol="ENTRADA", producto_id=cubierta.id, cantidad=0.25, unidad="KG"),
        dict(rol="SALIDA", producto_id=torta.id, cantidad=1, unidad="UN"),
    ])
    await configurar_mano_obra(session, costo_hora=600)

    costo = await costeo_grafo_service.costo_de_articulo(session, torta.id)
    arbol = costeo_arbol_service.arbol_de(costo)

    masas = [n for n in _procesos(arbol) if n["nombre"] == "Masa"]
    assert len(masas) == 2 and {m["capa"] for m in masas} == {2}
    # 0,5 kg y 0,25 kg de masa a 1000 + 30 min/10 kg × 600/h = 1030 el kilo.
    assert sorted(round(m["aporte"]["total"], 4) for m in masas) == [257.5, 515.0]
    assert round(_suma_aportes(arbol), 6) == round(costo.costo_unitario, 6)
    capas = costeo_arbol_service.capas_de(arbol)
    assert [c["capa"] for c in capas] == [0, 1, 2]
    assert round(sum(c["total"] for c in capas), 6) == round(costo.costo_unitario, 6)


async def test_coproducto_aporta_solo_su_parte(session):
    """48 × 90 g y 12 × 100 g: el cuadrado se lleva 4320/5520 del proceso."""
    harina = await _insumo(session, "Harina", 1000)
    plancha = await _semi(session, "PL", "Plancha")
    cuadrado = await _producto(session, codigo="CU", nombre="Cuadrado", lote_produccion=48)
    disco = await _producto(session, codigo="DI", nombre="Disco", lote_produccion=12)
    await _proceso(session, "ELAB-PL", 6, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=6, unidad="KG", minutos_directos=60),
        dict(rol="SALIDA", producto_id=plancha.id, cantidad=6, unidad="KG"),
    ])
    await _proceso(session, "FRAC-PL", 6, [
        dict(rol="ENTRADA", producto_id=plancha.id, cantidad=6, unidad="KG", minutos_directos=30),
        dict(rol="COPRODUCTO", producto_id=cuadrado.id, cantidad=48, unidad="UN", gramaje_g=90),
        dict(rol="COPRODUCTO", producto_id=disco.id, cantidad=12, unidad="UN", gramaje_g=100),
    ])
    await configurar_mano_obra(session, costo_hora=1000)

    costo = await costeo_grafo_service.costo_de_articulo(session, cuadrado.id)
    arbol = costeo_arbol_service.arbol_de(costo)

    proporcion = 4320 / 5520
    nodo_plancha = arbol["hijos"][0]
    # Harina 6000 + amasado 1000, el 78 % repartido en 48 cuadrados.
    assert round(nodo_plancha["aporte"]["total"], 6) == round(7000 * proporcion / 48, 6)
    assert round(arbol["aporte"]["mo"], 6) == round(500 * proporcion / 48, 6)
    assert round(_suma_aportes(arbol), 6) == round(costo.costo_unitario, 6)


# ── Endpoint ───────────────────────────────────────────────────────────────

async def test_endpoint_cuadra_con_el_costo_de_fabrica(client, session, motor_grafo):
    medialuna = await _medialuna(session)
    session.add(ParametrosPeriodo(periodo=DIC, pct_merma_general=5, pct_fabrica=30, pct_locales=80, pct_iva=21))
    await session.commit()

    response = await client.get(f"/costos/costeo-grafo/{medialuna.id}/arbol", params={"periodo": "2026-12"})

    assert response.status_code == 200
    body = response.json()
    assert body["costeo_por_capas"] is True and body["cerrado"] is False
    assert [c["capa"] for c in body["capas"]] == [0, 1]
    assert body["merma_general"] > 0
    assert abs(body["diferencia"]) <= 0.01
    assert body["totales"]["costo_unitario_fabrica"] == round(
        sum(c["total"] for c in body["capas"]) + body["merma_general"], 2
    )


async def test_producto_por_receta_tiene_una_capa(client, session):
    harina = await _insumo(session, "Harina", 1000)
    bolsa = await _insumo(session, "Bolsa", 10, "EMPAQUE")
    pan = await _producto(session, lote_produccion=100, tiempo_produccion=60)
    session.add_all([
        Costos(producto_id=pan.id, insumo_id=harina.id, cantidad=10),
        Costos(producto_id=pan.id, insumo_id=bolsa.id, cantidad=100),
    ])
    await configurar_mano_obra(session, costo_hora=5000)
    await session.commit()

    body = (await client.get(f"/costos/costeo-grafo/{pan.id}/arbol")).json()

    assert body["costeo_por_capas"] is False
    assert [c["capa"] for c in body["capas"]] == [0]
    assert {h["nombre"]: h["capa"] for h in body["arbol"]["hijos"]} == {"Harina": 1, "Bolsa": 1}
    assert body["arbol"]["aporte"]["insumos"] == 100 and body["arbol"]["aporte"]["empaque"] == 10
    assert body["arbol"]["aporte"]["mo"] == 50
    assert abs(body["diferencia"]) <= 0.01


async def test_mes_cerrado_usa_la_foto(client, session):
    harina = await _insumo(session, "Harina", 1000)
    pan = await _producto(session)
    session.add(Costos(producto_id=pan.id, insumo_id=harina.id, cantidad=1))
    await session.commit()
    await client.post("/costos/cierre/2026-11/cerrar")

    body = (await client.get(f"/costos/costeo-grafo/{pan.id}/arbol", params={"periodo": "2026-11"})).json()

    foto = (await cierre_service.fotos(session, NOV))[pan.id]
    assert body["cerrado"] is True
    assert body["totales"]["costo_unitario_fabrica"] == foto.resultado["costo_unitario_fabrica"]
    assert abs(body["diferencia"]) <= 0.01


async def test_producto_inexistente(client, session):
    assert (await client.get("/costos/costeo-grafo/999999/arbol")).status_code == 404


# ── Naturaleza en los reportes ─────────────────────────────────────────────

async def test_los_reportes_informan_la_naturaleza_sin_sacarla_del_cierre(client, session):
    harina = await _insumo(session, "Harina", 1000)
    pan = await _producto(session, nombre="Pan")
    masa = await _producto(session, codigo="MV", nombre="Masa vendible", naturaleza="SEMIELABORADO")
    session.add_all([
        Costos(producto_id=pan.id, insumo_id=harina.id, cantidad=1),
        Costos(producto_id=masa.id, insumo_id=harina.id, cantidad=1),
    ])
    await session.commit()

    estimaciones = {f["producto_id"]: f for f in await costeo_service.get_precio_productos(session)}
    sugeridos = {f["producto_id"]: f for f in (await client.get("/costos/precios-sugeridos")).json()}

    assert estimaciones[pan.id]["naturaleza"] == "TERMINADO"
    assert estimaciones[masa.id]["naturaleza"] == "SEMIELABORADO"
    assert sugeridos[masa.id]["naturaleza"] == "SEMIELABORADO"

    await client.post("/costos/cierre/2026-11/cerrar")
    assert masa.id in await cierre_service.fotos(session, NOV)
