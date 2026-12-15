"""cierre-mensual-costos: costeo de un mes con sus valores, cierre, foto,
reapertura y resumen.

Ver openspec/changes/cierre-mensual-costos/{specs/costos-cierre-mensual/
spec.md, design.md} en el repo `panacea-produccion`.
"""

from datetime import date

import pytest
from sqlalchemy import select

from app.models.cif import ParametrosPeriodo
from app.models.insumo_precio import InsumoPrecio
from app.models.insumos import Insumos
from app.models.procesos import Proceso, ProcesoLinea
from app.models.productos import Costos, Productos
from app.services import (
    cierre_service, costeo_contexto, costeo_grafo_service, costeo_service, insumo_precio_service,
    mano_obra_service,
)
from tests.unit.mano_obra_helpers import configurar_mano_obra

OCT = date(2026, 10, 1)
NOV = date(2026, 11, 1)
DIC = date(2026, 12, 1)


@pytest.fixture(autouse=True)
def _hoy(monkeypatch):
    monkeypatch.setattr(mano_obra_service, "hoy", lambda: date(2026, 12, 9))
    monkeypatch.setattr(insumo_precio_service, "hoy", lambda: date(2026, 12, 9))


async def _insumo(session, precio, nombre="Harina"):
    insumo = Insumos(nombre=nombre, unidad_medida="KG", cantidad=0, precio=precio, presentacion_cantidad=1)
    session.add(insumo)
    await session.flush()
    return insumo


def _precio(insumo, precio, desde, estado="APROBADO"):
    return InsumoPrecio(insumo_id=insumo.id, precio=precio, presentacion_cantidad=1,
                        vigente_desde=desde, origen="MANUAL", estado=estado)


async def _producto(session, insumo, cantidad=1, **overrides):
    datos = dict(
        codigo="P1", categoria="PANADERIA", nombre="Pan", utilidad=30, precio_actual=1000,
        unidad_medida="UN", lote_produccion=1, tiempo_produccion=0, responsable="Panaderia",
        is_producto=True, habilitado=True, prioridad=10,
    )
    datos.update(overrides)
    producto = Productos(**datos)
    session.add(producto)
    await session.flush()
    session.add(Costos(producto_id=producto.id, insumo_id=insumo.id, cantidad=cantidad))
    await session.commit()
    return producto


async def _costo(session, producto, periodo):
    return await costeo_service.get_cost_by_product(
        session, producto.id, contexto=await costeo_contexto.para(session, periodo)
    )


async def _con_historial(session):
    """45.000 desde el 1/10 y 48.000 desde el 15/11; hoy el insumo vale 50.000."""
    harina = await _insumo(session, 50_000)
    session.add_all([_precio(harina, 45_000, OCT), _precio(harina, 48_000, date(2026, 11, 15))])
    return await _producto(session, harina)


# ── Costeo de un mes ───────────────────────────────────────────────────────

def test_fecha_de_corte():
    assert costeo_contexto.fecha_corte(OCT) == date(2026, 10, 31)
    assert costeo_contexto.fecha_corte(date(2026, 2, 1)) == date(2026, 2, 28)
    assert costeo_contexto.fecha_corte(DIC) == date(2026, 12, 9)
    assert costeo_contexto.fecha_corte(date(2027, 1, 1)) == date(2026, 12, 9)


async def test_cada_mes_usa_el_precio_vigente_en_el_mes(session):
    producto = await _con_historial(session)

    assert (await _costo(session, producto, OCT))["costo_unitario_mp"] == 45_000
    assert (await _costo(session, producto, NOV))["costo_unitario_mp"] == 48_000
    # El mes en curso no cambia: el valor actual del insumo.
    assert (await _costo(session, producto, DIC))["costo_unitario_mp"] == 50_000
    assert (await costeo_service.get_cost_by_product(session, producto.id))["costo_unitario_mp"] == 50_000


async def test_un_precio_rechazado_o_propuesto_no_cuenta(session):
    harina = await _insumo(session, 50_000)
    session.add_all([
        _precio(harina, 45_000, OCT),
        _precio(harina, 99_000, date(2026, 10, 10), "PROPUESTO"),
        _precio(harina, 98_000, date(2026, 10, 11), "RECHAZADO"),
    ])
    producto = await _producto(session, harina)

    assert (await _costo(session, producto, OCT))["costo_unitario_mp"] == 45_000


async def test_cada_mes_usa_su_mano_de_obra(session):
    harina = await _insumo(session, 0)
    producto = await _producto(session, harina, tiempo_produccion=60)
    await configurar_mano_obra(session, costo_hora=10_000, periodo=OCT)
    await configurar_mano_obra(session, costo_hora=11_000, periodo=NOV)

    assert (await _costo(session, producto, OCT))["costo_unitario_mo"] == 10_000
    assert (await _costo(session, producto, NOV))["costo_unitario_mo"] == 11_000


async def _proceso(session, version, desde, hasta, kilos, harina, producto):
    proceso = Proceso(
        codigo="ELAB-P", version=version, nombre="Pan", tipo="ELABORACION", responsable="Panaderia",
        lote_referencia=1, lote_unidad="UN", minutos_setup=0, vigente_desde=desde, vigente_hasta=hasta,
    )
    session.add(proceso)
    await session.flush()
    session.add_all([
        ProcesoLinea(proceso_id=proceso.id, orden=0, rol="ENTRADA", insumo_id=harina.id, cantidad=kilos, unidad="KG"),
        ProcesoLinea(proceso_id=proceso.id, orden=1, rol="SALIDA", producto_id=producto.id, cantidad=1, unidad="UN"),
    ])
    await session.commit()


async def test_el_grafo_usa_la_version_del_proceso_vigente_en_el_mes(session):
    harina = await _insumo(session, 1000)
    producto = await _producto(session, harina)
    await _proceso(session, 1, date(2026, 1, 1), NOV, 1, harina, producto)
    await _proceso(session, 2, NOV, None, 2, harina, producto)

    octubre = await costeo_grafo_service.costo_de_articulo(
        session, producto.id, contexto=await costeo_contexto.para(session, OCT)
    )
    hoy = await costeo_grafo_service.costo_de_articulo(session, producto.id)

    assert octubre.costo_insumos == 1000
    assert hoy.costo_insumos == 2000


# ── Cierre ─────────────────────────────────────────────────────────────────

async def test_cerrar_guarda_una_foto_por_producto(client, session):
    producto = await _con_historial(session)
    await _producto(session, await _insumo(session, 1, "Sal"), codigo="X", nombre="Inactivo", habilitado=False)

    response = await client.post("/costos/cierre/2026-11/cerrar")

    assert response.status_code == 200
    body = response.json()
    assert body["cerrado"] is True and body["productos"] == 1
    # Sin mano de obra ni porcentajes el mes cierra igual, con los pendientes.
    assert body["productos_con_pendientes"] == 1
    foto = (await cierre_service.fotos(session, NOV))[producto.id]
    assert foto.mp == 48_000 and foto.motor == "CLASICO"
    assert "Mano de obra sin configurar" in foto.pendientes


async def test_no_se_cierra_un_mes_futuro_ni_dos_veces(client, session):
    assert (await client.post("/costos/cierre/2027-01/cerrar")).status_code == 400
    assert (await client.post("/costos/cierre/2026-11/cerrar")).status_code == 200
    assert (await client.post("/costos/cierre/2026-11/cerrar")).status_code == 409
    assert (await client.post("/costos/cierre/2026-10/reabrir")).status_code == 409


async def test_un_mes_cerrado_no_cambia(client, session):
    producto = await _con_historial(session)
    vivo = (await client.get(f"/costos/costos_materia_prima/{producto.id}", params={"periodo": "2026-11"})).json()
    assert vivo["cerrado"] is False and vivo["costo_unitario_mp"] == 48_000
    await client.post("/costos/cierre/2026-11/cerrar")

    # Un precio aprobado después, con vigencia en noviembre.
    receta = (await session.execute(select(Costos).where(Costos.producto_id == producto.id))).scalars().one()
    session.add(_precio(receta.insumo, 60_000, date(2026, 11, 20)))
    await session.commit()

    cerrado = (await client.get(f"/costos/costos_materia_prima/{producto.id}", params={"periodo": "2026-11"})).json()
    assert cerrado["cerrado"] is True
    assert cerrado["costo_unitario_mp"] == 48_000
    assert set(cerrado) == set(vivo)

    reporte = (await client.get("/costos/precios-sugeridos", params={"periodo": "2026-11"})).json()
    assert all(f["cerrado"] for f in reporte)

    # Reabrir descarta la foto: ahora vale el precio corregido.
    assert (await client.post("/costos/cierre/2026-11/reabrir")).json()["veces_reabierto"] == 1
    reabierto = (await client.get(f"/costos/costos_materia_prima/{producto.id}", params={"periodo": "2026-11"})).json()
    assert reabierto["cerrado"] is False and reabierto["costo_unitario_mp"] == 60_000
    assert await cierre_service.fotos(session, NOV) == {}


@pytest.mark.parametrize(
    "url, payload",
    [
        ("/costos/configuracion/parametros", {"pct_fabrica": 30}),
        ("/costos/configuracion/cif", {"importes": [], "horas_normales_mes": 100}),
        ("/costos/configuracion/mano-obra", {
            "sueldo_bruto_promedio": 1, "pct_cargas": 0, "pct_sac": 0, "pct_vacaciones": 0, "horas": [],
        }),
    ],
)
async def test_la_configuracion_de_un_mes_cerrado_es_de_solo_lectura(client, session, url, payload):
    await client.post("/costos/cierre/2026-11/cerrar")

    cerrado = await client.put(url, params={"periodo": "2026-11"}, json=payload)
    abierto = await client.put(url, params={"periodo": "2026-12"}, json=payload)

    assert cerrado.status_code == 409
    assert abierto.status_code == 200


# ── Resumen ────────────────────────────────────────────────────────────────

async def test_resumen_con_variacion_por_componente(client, session):
    """De 200 a 220: +15 de materia prima y +5 de mano de obra."""
    harina = await _insumo(session, 165)
    session.add_all([_precio(harina, 150, OCT), _precio(harina, 165, NOV)])
    producto = await _producto(session, harina, tiempo_produccion=60)
    await configurar_mano_obra(session, costo_hora=50, periodo=OCT)
    await configurar_mano_obra(session, costo_hora=55, periodo=NOV)
    session.add_all([ParametrosPeriodo(periodo=OCT, pct_fabrica=0, pct_locales=0)])
    await session.commit()
    await client.post("/costos/cierre/2026-10/cerrar")

    body = (await client.get("/costos/cierre/2026-11/resumen")).json()

    assert body["anterior_cerrado"] is True and body["cerrado"] is False
    fila = next(f for f in body["productos"] if f["producto_id"] == producto.id)
    assert (fila["costo_fabrica_anterior"], fila["costo_fabrica"]) == (200, 220)
    assert (fila["dif"], fila["dif_pct"]) == (20, 10)
    assert (fila["dif_mp"], fila["dif_mo"], fila["dif_empaque"], fila["dif_cif"]) == (15, 5, 0, 0)


async def test_estado_de_un_mes_sin_cierre(client, session):
    body = (await client.get("/costos/cierre/2026-11")).json()
    assert body["estado"] == "ABIERTO" and body["cerrado"] is False and body["productos"] == 0
