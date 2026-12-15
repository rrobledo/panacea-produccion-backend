"""costo-fabrica-y-precios-sugeridos: costo de fábrica, empaque, merma,
incidencia por insumo, porcentajes y precios sugeridos.

Ver openspec/changes/costo-fabrica-y-precios-sugeridos/{specs/costos-producto/
spec.md, design.md} en el repo `panacea-produccion`.
"""

from datetime import date

import pytest

from app.models.cif import CifItem, CifValor, ParametrosPeriodo, PorcentajeOverride
from app.models.insumos import Insumos
from app.models.procesos import Proceso, ProcesoLinea
from app.models.productos import Costos, Productos
from app.services import costeo_grafo_service, costeo_service, mano_obra_service, precio_sugerido_service
from app.services.costeo_service import _diferencia_pct
from tests.unit.mano_obra_helpers import configurar_mano_obra

NOV = date(2026, 11, 1)
DIC = date(2026, 12, 1)


@pytest.fixture(autouse=True)
def _hoy(monkeypatch):
    monkeypatch.setattr(mano_obra_service, "hoy", lambda: date(2026, 12, 9))


async def _producto(session, **overrides):
    datos = dict(
        codigo="P1", categoria="PANADERIA", nombre="Pan", utilidad=30, precio_actual=1000,
        unidad_medida="UN", lote_produccion=100, tiempo_produccion=0, responsable="Panaderia",
        is_producto=True, habilitado=True, prioridad=10,
    )
    datos.update(overrides)
    producto = Productos(**datos)
    session.add(producto)
    await session.commit()
    return producto


async def _insumo(session, nombre, precio_kg, categoria="MATERIA_PRIMA"):
    insumo = Insumos(nombre=nombre, unidad_medida="KG", cantidad=0, precio=precio_kg,
                     presentacion_cantidad=1, categoria=categoria)
    session.add(insumo)
    await session.flush()
    return insumo


async def _receta(session, producto, insumo, cantidad):
    session.add(Costos(producto_id=producto.id, insumo_id=insumo.id, cantidad=cantidad))


async def _parametros(session, periodo=DIC, **valores):
    session.add(ParametrosPeriodo(periodo=periodo, **valores))
    await session.commit()


# ── Precios ────────────────────────────────────────────────────────────────

def test_precios_del_spec():
    mes = precio_sugerido_service.ParametrosMes(periodo=DIC, pct_iva=21)

    precios = mes.precios(229.24, 30, 80)

    assert precios == {
        "precio_fabrica": 298.01, "precio_local_sugerido": 536.42, "precio_local_sugerido_iva": 649.07,
    }


@pytest.mark.parametrize("paso, esperado", [(10, 650), (1, 650), (0.5, 649.5), (100, 700)])
def test_redondeo_hacia_arriba(paso, esperado):
    mes = precio_sugerido_service.ParametrosMes(periodo=DIC, pct_iva=21, redondeo_precio=paso)
    assert mes.precios(229.24, 30, 80)["precio_local_sugerido_iva"] == esperado


def test_diferencia_contra_el_sugerido():
    assert _diferencia_pct(600, 650) == -7.69
    assert _diferencia_pct(None, 650) is None


# ── Parámetros ─────────────────────────────────────────────────────────────

async def test_parametros_por_defecto(session):
    mes = await precio_sugerido_service.parametros(session, DIC)

    assert (mes.pct_fabrica, mes.pct_locales, mes.pct_merma_general, mes.pct_iva) == (0, 0, 0, 21)
    assert mes.redondeo_precio is None
    assert not mes.configurado


async def test_cada_campo_se_copia_del_ultimo_mes_que_lo_tiene(session):
    await _parametros(session, NOV, pct_fabrica=30, pct_locales=80, pct_iva=21)
    await _parametros(session, DIC, pct_fabrica=35, horas_normales_mes=100)

    mes = await precio_sugerido_service.parametros(session, DIC)

    assert mes.pct_fabrica == 35 and mes.pct_locales == 80
    assert "pct_locales" in mes.copiados and "pct_fabrica" not in mes.copiados
    assert mes.configurado


async def test_excepciones_por_categoria_y_por_producto(session):
    await _parametros(session, pct_fabrica=30, pct_locales=80)
    pan = await _producto(session, codigo="A", nombre="Pan")
    torta = await _producto(session, codigo="B", nombre="Torta", categoria="PASTELERIA")
    tarta = await _producto(session, codigo="C", nombre="Tarta", categoria="PASTELERIA")
    session.add_all([
        PorcentajeOverride(categoria="PASTELERIA", pct_fabrica=40),
        PorcentajeOverride(producto_id=tarta.id, pct_fabrica=25),
    ])
    await session.commit()

    mes = await precio_sugerido_service.parametros(session, DIC)

    assert mes.porcentajes_de(pan) == (30, 80)
    assert mes.porcentajes_de(torta) == (40, 80)
    assert mes.porcentajes_de(tarta) == (25, 80)


# ── Costo de fábrica (motor clásico) ───────────────────────────────────────

async def _producto_del_spec(session):
    """MP 112,74 + empaque 10 + MO 69,78 + CIF 36,72 por unidad (lote de 100, 1 hora)."""
    producto = await _producto(session, tiempo_produccion=60)
    await _receta(session, producto, await _insumo(session, "Harina", 1127.4), 10)
    await _receta(session, producto, await _insumo(session, "Bolsa", 10, "EMPAQUE"), 100)
    await configurar_mano_obra(session, costo_hora=6978)  # 100 horas → horas normales 100
    item = CifItem(nombre="Alquiler", categoria="INMUEBLE")
    session.add(item)
    await session.flush()
    session.add(CifValor(cif_item_id=item.id, periodo=DIC, importe=367_200))
    await session.commit()
    return producto


async def test_costo_de_fabrica_y_precios(client, session):
    producto = await _producto_del_spec(session)
    await _parametros(session, pct_fabrica=30, pct_locales=80, pct_iva=21, redondeo_precio=10)

    body = (await client.get(f"/costos/costos_materia_prima/{producto.id}")).json()

    assert body["costo_unitario_mp"] == 112.74
    assert body["costo_unitario_empaque"] == 10
    assert body["costo_unitario_mo"] == 69.78
    assert body["costo_unitario_fab"] == 36.72
    assert body["costo_unitario_fabrica"] == 229.24
    assert body["precio_fabrica"] == 298.01
    assert body["precio_local_sugerido"] == 536.42
    assert body["precio_local_sugerido_iva"] == 650
    assert body["pendientes_costeo"] == []
    categorias = {d["insumo_nombre"]: d["categoria"] for d in body["detalle_costo"]}
    assert categorias == {"Harina": "MATERIA_PRIMA", "Bolsa": "EMPAQUE"}


async def test_la_merma_general_no_alcanza_al_empaque(client, session):
    producto = await _producto(session)
    await _receta(session, producto, await _insumo(session, "Harina", 100), 100)
    await _receta(session, producto, await _insumo(session, "Bolsa", 10, "EMPAQUE"), 100)
    await _parametros(session, pct_merma_general=5)

    body = (await client.get(f"/costos/costos_materia_prima/{producto.id}")).json()

    assert body["costo_unitario_mp"] == 100
    assert body["costo_unitario_merma"] == 5
    assert body["costo_unitario_empaque"] == 10
    assert body["costo_unitario_fabrica"] == 115


async def test_sin_porcentajes_queda_pendiente(client, session):
    producto = await _producto(session)

    body = (await client.get(f"/costos/costos_materia_prima/{producto.id}")).json()

    assert "Porcentajes sin configurar" in body["pendientes_costeo"]
    assert body["precio_fabrica"] == body["costo_unitario_fabrica"]


async def test_precio_productos_usa_los_porcentajes(session):
    producto = await _producto_del_spec(session)
    await _parametros(session, pct_fabrica=30, pct_locales=80, pct_iva=21)

    fila = {f["producto_id"]: f for f in await costeo_service.get_precio_productos(session)}[producto.id]

    assert fila["costo_total_new"] == 229.24
    assert fila["precio_sugerido"] == 298.01
    assert fila["precio_sugerido_final"] == 649.07


# ── Incidencia por insumo (motor de procesos) ──────────────────────────────

async def _proceso(session, codigo, lote, lineas):
    proceso = Proceso(
        codigo=codigo, version=1, nombre=codigo, tipo="ELABORACION", responsable="Panaderia",
        lote_referencia=lote, lote_unidad="KG", minutos_setup=0, vigente_desde=date(2026, 1, 1),
    )
    session.add(proceso)
    await session.flush()
    session.add_all(ProcesoLinea(proceso_id=proceso.id, orden=i, **linea) for i, linea in enumerate(lineas))
    await session.commit()


async def _medialuna(session, minutos_masa=0):
    manteca = await _insumo(session, "Manteca", 8000)
    harina = await _insumo(session, "Harina", 1000)
    bolsa = await _insumo(session, "Bolsa", 10, "EMPAQUE")
    masa = await _producto(session, codigo="M", nombre="Masa", naturaleza="SEMIELABORADO",
                           unidad_base="KG", is_producto=False)
    medialuna = await _producto(session, codigo="ML", nombre="Medialuna", lote_produccion=1)
    await _proceso(session, "ELAB-M", 10, [
        dict(rol="ENTRADA", insumo_id=manteca.id, cantidad=2, unidad="KG", minutos_directos=minutos_masa),
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=8, unidad="KG"),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=9.5, unidad="KG"),
    ])
    await _proceso(session, "FORM-ML", 1, [
        dict(rol="ENTRADA", producto_id=masa.id, cantidad=0.045, unidad="KG"),
        dict(rol="ENTRADA", insumo_id=bolsa.id, cantidad=1, unidad="UN"),
        dict(rol="SALIDA", producto_id=medialuna.id, cantidad=1, unidad="UN"),
    ])
    return medialuna


async def test_la_manteca_dentro_de_la_masa(session):
    medialuna = await _medialuna(session, minutos_masa=60)
    await configurar_mano_obra(session, costo_hora=1000)

    costo = await costeo_grafo_service.costo_de_articulo(session, medialuna.id)

    insumos = {f["nombre"]: f for f in costo.insumos.values()}
    assert round(insumos["Manteca"]["importe"], 2) == 75.79
    assert insumos["Bolsa"]["categoria"] == "EMPAQUE"
    # El desglose más la mano de obra y el CIF de la masa suman el costo de insumos.
    assert costo.mano_obra_anidada > 0
    assert round(sum(f["importe"] for f in costo.insumos.values()) + costo.mano_obra_anidada
                 + costo.cif_anidado, 6) == round(costo.costo_insumos, 6)


async def test_con_el_motor_de_procesos_el_detalle_lista_insumos_puros(client, session, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "motor_grafo", True)
    medialuna = await _medialuna(session, minutos_masa=60)
    await configurar_mano_obra(session, costo_hora=1000)

    body = (await client.get(f"/costos/costos_materia_prima/{medialuna.id}")).json()

    assert body["costeo_por_capas"] is True
    detalle = {d["insumo_nombre"]: d for d in body["detalle_costo"]}
    assert set(detalle) == {"Manteca", "Harina", "Bolsa"}
    assert detalle["Manteca"]["costo_individual"] == 75.79
    assert body["costo_unitario_empaque"] == 10
    # 60 minutos de masa a 1000 la hora, por 0,045 de 9,5 kg: mano de obra, no MP.
    assert body["costo_unitario_mo"] == round(1000 * 0.045 / 9.5, 2)
    assert body["costo_unitario_mp"] == round((16000 + 8000) * 0.045 / 9.5, 2)
    assert [d["tipo"] for d in body["detalle_procesos"]] == ["SEMIELABORADO", "INSUMO"]


# ── API ────────────────────────────────────────────────────────────────────

async def test_api_parametros_del_mes(client, session):
    guardado = await client.put(
        "/costos/configuracion/parametros", params={"periodo": "2026-12"},
        json={"pct_fabrica": 30, "pct_locales": 80, "pct_merma_general": 2, "pct_iva": 21, "redondeo_precio": 10},
    )
    assert guardado.status_code == 200
    assert guardado.json()["copiados"] == [] and guardado.json()["configurado"] is True

    enero = (await client.get("/costos/configuracion/parametros", params={"periodo": "2027-01"})).json()
    assert enero["pct_fabrica"] == 30
    assert set(enero["copiados"]) == {"pct_fabrica", "pct_locales", "pct_merma_general", "pct_iva", "redondeo_precio"}


async def test_api_reemplaza_las_excepciones(client, session):
    producto = await _producto(session)
    url = "/costos/configuracion/parametros/overrides"

    primero = await client.put(url, json=[
        {"categoria": "PASTELERIA", "pct_fabrica": 40},
        {"producto_id": producto.id, "pct_locales": 50},
    ])
    assert primero.status_code == 200
    assert len(primero.json()["overrides"]) == 2
    assert primero.json()["overrides"][1]["producto_nombre"] == "Pan"

    segundo = await client.put(url, json=[{"categoria": "PANADERIA", "pct_fabrica": 10}])
    assert [o["categoria"] for o in segundo.json()["overrides"]] == ["PANADERIA"]


@pytest.mark.parametrize(
    "url, payload",
    [
        ("/costos/configuracion/parametros", {"pct_fabrica": -1}),
        ("/costos/configuracion/parametros", {"redondeo_precio": 0}),
        ("/costos/configuracion/parametros/overrides", [{"pct_fabrica": 10}]),
        ("/costos/configuracion/parametros/overrides", [{"categoria": "X", "producto_id": 1}]),
        ("/costos/configuracion/parametros/overrides", [{"producto_id": 999, "pct_fabrica": 1}]),
        ("/costos/configuracion/parametros/overrides", [{"categoria": "X"}, {"categoria": "X"}]),
    ],
)
async def test_api_parametros_invalidos(client, session, url, payload):
    response = await client.put(url, json=payload)
    assert response.status_code == 400


async def test_api_reporte_de_precios_sugeridos(client, session):
    producto = await _producto_del_spec(session)
    await _parametros(session, pct_fabrica=30, pct_locales=80, pct_iva=21)
    await _producto(session, codigo="X", nombre="No habilitado", habilitado=False)

    response = await client.get("/costos/precios-sugeridos")

    assert response.status_code == 200
    filas = response.json()
    assert [f["producto_id"] for f in filas] == [producto.id]
    assert filas[0]["costo_unitario_fabrica"] == 229.24
    assert filas[0]["precio_local_sugerido_iva"] == 649.07
    assert filas[0]["precio_va"] is None and filas[0]["dif_va_pct"] is None
    assert filas[0]["debajo_sugerido"] is False


async def test_api_insumo_sin_categoria_es_materia_prima(client, session):
    creado = await client.post(
        "/costos/insumos", json={"nombre": "Sal", "unidad_medida": "GR", "precio": 100, "cantidad": 1000}
    )
    assert creado.json()["categoria"] == "MATERIA_PRIMA"

    editado = await client.put(
        f"/costos/insumos/{creado.json()['id']}",
        json={"nombre": "Sal", "unidad_medida": "GR", "precio": 100, "categoria": "EMPAQUE"},
    )
    assert editado.json()["categoria"] == "EMPAQUE"

    invalido = await client.put(
        f"/costos/insumos/{creado.json()['id']}",
        json={"nombre": "Sal", "unidad_medida": "GR", "precio": 100, "categoria": "OTRA"},
    )
    assert invalido.status_code == 400


async def test_coproductos_reparten_tambien_el_desglose(session):
    """48 × 90 g y 12 × 100 g de 6 kg: el cuadrado lleva 4320/5520 de cada insumo."""
    harina = await _insumo(session, "Harina", 1000)
    plancha = await _producto(session, codigo="PL", nombre="Plancha", naturaleza="SEMIELABORADO",
                              unidad_base="KG", is_producto=False)
    cuadrado = await _producto(session, codigo="CU", nombre="Cuadrado", lote_produccion=48)
    disco = await _producto(session, codigo="DI", nombre="Disco", lote_produccion=12)
    await _proceso(session, "ELAB-PL", 6, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=6, unidad="KG", minutos_directos=60),
        dict(rol="SALIDA", producto_id=plancha.id, cantidad=6, unidad="KG"),
    ])
    await _proceso(session, "FRAC-PL", 6, [
        dict(rol="ENTRADA", producto_id=plancha.id, cantidad=6, unidad="KG"),
        dict(rol="COPRODUCTO", producto_id=cuadrado.id, cantidad=48, unidad="UN", gramaje_g=90),
        dict(rol="COPRODUCTO", producto_id=disco.id, cantidad=12, unidad="UN", gramaje_g=100),
    ])
    await configurar_mano_obra(session, costo_hora=1000)

    costo = await costeo_grafo_service.costo_de_articulo(session, cuadrado.id)

    proporcion = 4320 / 5520
    harina_fila = next(iter(costo.insumos.values()))
    assert round(harina_fila["importe"], 6) == round(6000 * proporcion, 6)
    assert round(costo.mano_obra_anidada, 6) == round(1000 * proporcion, 6)
    assert round(harina_fila["importe"] + costo.mano_obra_anidada + costo.cif_anidado, 6) == round(costo.costo_insumos, 6)
