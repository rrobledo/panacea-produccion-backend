"""historico-precios-insumos: historial de precios de insumos."""

from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models.compra import Compra, CompraDetalle
from app.models.insumo_precio import ESTADO_APROBADO, ESTADO_PROPUESTO, ESTADO_RECHAZADO, InsumoPrecio
from app.models.insumos import Insumos
from app.models.proveedor import Proveedor
from app.services import insumo_precio_service as svc


def test_precio_unitario_de_una_fila_del_historial():
    fila = InsumoPrecio(precio=45000, presentacion_cantidad=25000, vigente_desde=date(2026, 12, 1))
    assert fila.precio_unitario == 1.8


def test_precio_unitario_de_una_fila_sin_presentacion():
    fila = InsumoPrecio(precio=45000, presentacion_cantidad=None, vigente_desde=date(2026, 12, 1))
    assert fila.precio_unitario is None


# ── servicio ────────────────────────────────────────────────────────────────


HOY = date(2026, 12, 8)


@pytest.fixture(autouse=True)
def _hoy_fijo(monkeypatch):
    monkeypatch.setattr(svc, "hoy", lambda: HOY)


async def _insumo(session, precio=45000, presentacion=25000, nombre="Harina"):
    insumo = Insumos(nombre=nombre, unidad_medida="GR", cantidad=0, precio=precio, presentacion_cantidad=presentacion)
    session.add(insumo)
    await session.flush()
    return insumo


def _fila(insumo, precio, desde, estado=ESTADO_APROBADO, presentacion=25000):
    return InsumoPrecio(
        insumo_id=insumo.id, precio=precio, presentacion_cantidad=presentacion,
        vigente_desde=desde, origen="MANUAL", estado=estado,
    )


async def _compra(session, insumo, fecha, cantidad=2, precio_unitario=48000, descuento=0, numero="0001"):
    proveedor = (await session.execute(select(Proveedor).where(Proveedor.cuit == "30-1"))).scalars().first()
    if proveedor is None:
        p = Proveedor(nombre="Molino SA", cuit="30-1", fecha_alta=date(2026, 1, 1))
        session.add(p)
        await session.flush()
        proveedor_id = p.id
    else:
        proveedor_id = proveedor.id
    compra = Compra(proveedor_id=proveedor_id, tipo_comprobante="FACTURA_A", numero=numero, fecha=fecha)
    session.add(compra)
    await session.flush()
    neto = cantidad * precio_unitario - descuento
    fila = CompraDetalle(
        compra_id=compra.id, tipo="INSUMO", insumo_id=insumo.id, descripcion=insumo.nombre, cantidad=cantidad,
        precio_unitario=precio_unitario, descuento=descuento, importe_neto=neto, importe_total=neto,
    )
    session.add(fila)
    await svc.proponer_desde_compra(session, compra, [fila])
    return fila


async def _historial(session, insumo):
    return (
        await session.execute(select(InsumoPrecio).where(InsumoPrecio.insumo_id == insumo.id).order_by(InsumoPrecio.id))
    ).scalars().all()


async def test_precio_vigente_en_una_fecha_pasada(session):
    insumo = await _insumo(session)
    session.add_all([_fila(insumo, 40000, date(2026, 10, 1)), _fila(insumo, 45000, date(2026, 11, 15))])
    await session.flush()

    assert (await svc.precio_vigente(session, insumo.id, date(2026, 11, 10))).precio == 40000
    assert (await svc.precio_vigente(session, insumo.id, date(2026, 11, 20))).precio == 45000
    assert await svc.precio_vigente(session, insumo.id, date(2026, 9, 30)) is None


async def test_con_la_misma_fecha_gana_el_ultimo_registrado(session):
    insumo = await _insumo(session)
    session.add(_fila(insumo, 40000, date(2026, 11, 1)))
    await session.flush()
    session.add(_fila(insumo, 41000, date(2026, 11, 1)))
    await session.flush()

    assert (await svc.precio_vigente(session, insumo.id, HOY)).precio == 41000


async def test_propuestos_y_rechazados_no_estan_vigentes(session):
    insumo = await _insumo(session)
    session.add_all([
        _fila(insumo, 40000, date(2026, 11, 1)),
        _fila(insumo, 99000, date(2026, 12, 1), estado=ESTADO_PROPUESTO),
        _fila(insumo, 88000, date(2026, 12, 2), estado=ESTADO_RECHAZADO),
    ])
    await session.flush()

    assert (await svc.precio_vigente(session, insumo.id, HOY)).precio == 40000


async def test_registrar_manual_es_el_vigente_de_hoy(session):
    insumo = await _insumo(session, precio=48000)
    svc.registrar_manual(session, insumo, usuario_id=None)
    await session.flush()

    vigente = await svc.precio_vigente(session, insumo.id, HOY)
    assert vigente.precio == 48000 and vigente.vigente_desde == HOY and vigente.origen == "MANUAL"


async def test_propuesta_desde_compra_no_toca_el_insumo(session):
    insumo = await _insumo(session)
    session.add(_fila(insumo, 45000, date(2026, 11, 1)))
    await _compra(session, insumo, date(2026, 12, 1))

    propuesta = (await _historial(session, insumo))[-1]
    assert propuesta.estado == ESTADO_PROPUESTO and propuesta.origen == "COMPRA"
    assert propuesta.precio == 48000 and propuesta.vigente_desde == date(2026, 12, 1)
    assert propuesta.presentacion_cantidad == 25000 and propuesta.compra_detalle_id is not None
    assert insumo.precio == 45000


async def test_sin_propuesta_a_igual_precio(session):
    insumo = await _insumo(session)
    session.add(_fila(insumo, 48000, date(2026, 11, 1)))
    await _compra(session, insumo, date(2026, 12, 1))

    assert len(await _historial(session, insumo)) == 1


async def test_la_propuesta_descuenta_el_descuento(session):
    insumo = await _insumo(session)
    session.add(_fila(insumo, 45000, date(2026, 11, 1)))
    await _compra(session, insumo, date(2026, 12, 1), cantidad=2, precio_unitario=50000, descuento=4000)

    assert (await _historial(session, insumo))[-1].precio == 48000


async def test_queda_una_sola_propuesta_pendiente_la_mas_nueva(session):
    insumo = await _insumo(session)
    session.add(_fila(insumo, 45000, date(2026, 11, 1)))
    await _compra(session, insumo, date(2026, 12, 1), precio_unitario=48000, numero="1")
    await _compra(session, insumo, date(2026, 12, 5), precio_unitario=49000, numero="2")
    await _compra(session, insumo, date(2026, 12, 3), precio_unitario=47000, numero="3")

    estados = {f.precio: f.estado for f in await _historial(session, insumo) if f.origen == "COMPRA"}
    assert estados == {48000: ESTADO_RECHAZADO, 49000: ESTADO_PROPUESTO, 47000: ESTADO_RECHAZADO}


async def test_insumo_sin_precio_vigente_siempre_propone(session):
    insumo = await _insumo(session)
    await _compra(session, insumo, date(2026, 12, 1), precio_unitario=45000)

    assert [f.estado for f in await _historial(session, insumo)] == [ESTADO_PROPUESTO]


async def test_aprobar_actualiza_el_insumo(session):
    insumo = await _insumo(session)
    session.add(_fila(insumo, 45000, date(2026, 11, 15)))
    await _compra(session, insumo, date(2026, 12, 1))
    propuesta = (await _historial(session, insumo))[-1]

    await svc.aprobar(session, propuesta.id, usuario_id=None)

    assert propuesta.estado == ESTADO_APROBADO and propuesta.resuelto_en is not None
    assert insumo.precio == 48000 and insumo.precio_unitario == 48000 / 25000


async def test_aprobar_con_correcciones(session):
    insumo = await _insumo(session)
    session.add(_fila(insumo, 45000, date(2026, 11, 15)))
    await _compra(session, insumo, date(2026, 12, 1))
    propuesta = (await _historial(session, insumo))[-1]

    await svc.aprobar(session, propuesta.id, usuario_id=None, presentacion_cantidad=50000)

    assert propuesta.presentacion_cantidad == 50000
    assert insumo.presentacion_cantidad == 50000 and insumo.precio_unitario == 48000 / 50000


async def test_aprobar_con_fecha_anterior_no_pisa_un_precio_mas_nuevo(session):
    insumo = await _insumo(session)
    session.add(_fila(insumo, 45000, date(2026, 11, 15)))
    await _compra(session, insumo, date(2026, 11, 1), precio_unitario=40000)
    propuesta = (await _historial(session, insumo))[-1]

    await svc.aprobar(session, propuesta.id, usuario_id=None)

    assert propuesta.estado == ESTADO_APROBADO
    assert insumo.precio == 45000


async def test_rechazar_no_cambia_el_insumo(session):
    insumo = await _insumo(session)
    session.add(_fila(insumo, 45000, date(2026, 11, 15)))
    await _compra(session, insumo, date(2026, 12, 1))
    propuesta = (await _historial(session, insumo))[-1]

    await svc.rechazar(session, propuesta.id, usuario_id=None)

    assert propuesta.estado == ESTADO_RECHAZADO and insumo.precio == 45000


async def test_no_se_resuelve_dos_veces(session):
    insumo = await _insumo(session)
    await _compra(session, insumo, date(2026, 12, 1))
    propuesta = (await _historial(session, insumo))[-1]
    await svc.rechazar(session, propuesta.id, usuario_id=None)

    for accion in (svc.aprobar, svc.rechazar):
        with pytest.raises(HTTPException) as error:
            await accion(session, propuesta.id, usuario_id=None)
        assert error.value.status_code == 409


async def test_aprobar_rechaza_fecha_futura_y_falta_de_presentacion(session):
    insumo = await _insumo(session, presentacion=None)
    await _compra(session, insumo, date(2026, 12, 1))
    propuesta = (await _historial(session, insumo))[-1]

    with pytest.raises(HTTPException) as sin_presentacion:
        await svc.aprobar(session, propuesta.id, usuario_id=None)
    with pytest.raises(HTTPException) as futura:
        await svc.aprobar(session, propuesta.id, usuario_id=None, presentacion_cantidad=25000,
                          vigente_desde=date(2026, 12, 9))

    assert sin_presentacion.value.status_code == futura.value.status_code == 400
    assert propuesta.estado == ESTADO_PROPUESTO and propuesta.presentacion_cantidad is None
