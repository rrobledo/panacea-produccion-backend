"""cif-y-depreciacion: costos indirectos de fábrica, depreciación y tasa CIF.

Ver openspec/changes/cif-y-depreciacion/{specs/costos-indirectos/spec.md,
design.md} en el repo `panacea-produccion`.
"""

from datetime import date

import pytest

from app.models.cif import Bien, CifItem, CifValor, ParametrosPeriodo
from app.models.compra import Compra, CompraDetalle
from app.models.item_gasto import ItemGasto
from app.models.mano_obra import ManoObraPeriodo, Personal, PersonalHoras
from app.models.productos import Productos
from app.models.proveedor import Proveedor
from app.services import cif_service, mano_obra_service

NOV = date(2026, 11, 1)
DIC = date(2026, 12, 1)


@pytest.fixture(autouse=True)
def _hoy(monkeypatch):
    monkeypatch.setattr(mano_obra_service, "hoy", lambda: date(2026, 12, 9))


async def _item(session, nombre, categoria="SERVICIOS", activo=True, item_gasto_id=None):
    item = CifItem(nombre=nombre, categoria=categoria, activo=activo, item_gasto_id=item_gasto_id)
    session.add(item)
    await session.flush()
    return item


async def _importe(session, item, periodo, importe):
    session.add(CifValor(cif_item_id=item.id, periodo=periodo, importe=importe))


async def _horno(session, **overrides):
    datos = dict(nombre="Horno", valor_compra=12_000_000, valor_residual=0, vida_util_meses=120,
                 fecha_alta=date(2026, 3, 15))
    datos.update(overrides)
    bien = Bien(**datos)
    session.add(bien)
    await session.flush()
    return bien


async def _mes_spec(session):
    """CIF 6.500.000 + depreciación 550.000 sobre 1.280 horas normales."""
    for nombre, importe in [("Alquiler", 3_000_000), ("Energía", 1_500_000), ("Gas", 2_000_000)]:
        await _importe(session, await _item(session, nombre), DIC, importe)
    await _horno(session)
    await _horno(session, nombre="Amasadora", valor_compra=5_400_000, vida_util_meses=12, fecha_alta=DIC)
    session.add(ParametrosPeriodo(periodo=DIC, horas_normales_mes=1280))
    await session.commit()


# ── 2.1 · resolución del mes ───────────────────────────────────────────────

async def test_total_del_mes(session):
    await _mes_spec(session)

    mes = await cif_service.resolver(session, DIC)

    assert mes.total_cif == 6_500_000
    assert mes.total_depreciacion == 550_000
    assert round(mes.tasa_hora, 2) == 5_507.81
    assert mes.configurado


async def test_importe_estimado_desde_el_mes_anterior(session):
    luz = await _item(session, "Energía")
    await _importe(session, luz, NOV, 1_000_000)
    await session.commit()

    item = (await cif_service.resolver(session, DIC)).items[0]

    assert item.importe == 1_000_000
    assert item.estimado is True


async def test_item_desactivado_no_cuenta_salvo_que_tenga_importe_del_mes(session):
    luz = await _item(session, "Energía", activo=False)
    gas = await _item(session, "Gas", activo=False)
    await _importe(session, luz, NOV, 1_000_000)
    await _importe(session, gas, DIC, 500_000)
    await session.commit()

    mes = await cif_service.resolver(session, DIC)

    assert {i.nombre: i.importe for i in mes.items} == {"Energía": 0, "Gas": 500_000}
    assert (await cif_service.resolver(session, NOV)).total_cif == 1_000_000


async def _compra(session, item_gasto, fecha, neto, numero):
    proveedor = Proveedor(nombre=f"Edenor {numero}", cuit=f"30-{numero}", fecha_alta=date(2026, 1, 1))
    session.add(proveedor)
    await session.flush()
    compra = Compra(proveedor_id=proveedor.id, tipo_comprobante="FACTURA_A", numero=numero, fecha=fecha)
    session.add(compra)
    await session.flush()
    session.add(CompraDetalle(
        compra_id=compra.id, tipo="LIBRE", item_gasto_id=item_gasto.id, descripcion="Luz",
        precio_unitario=neto, importe_neto=neto, importe_iva=neto * 0.21, importe_total=neto * 1.21,
    ))


async def test_sugerencia_desde_compras_del_mes(session):
    energia = ItemGasto(nombre="Energía")
    session.add(energia)
    await session.flush()
    luz = await _item(session, "Energía eléctrica", item_gasto_id=energia.id)
    await _compra(session, energia, date(2026, 12, 3), 700_000, "1")
    await _compra(session, energia, date(2026, 12, 31), 800_000, "2")
    await _compra(session, energia, date(2026, 11, 30), 999_000, "3")
    await _compra(session, energia, date(2027, 1, 1), 999_000, "4")
    await session.commit()

    item = (await cif_service.resolver(session, DIC, con_sugerencias=True)).items[0]

    assert item.sugerido == 1_500_000
    # La sugerencia no cambia el importe guardado.
    assert item.importe == 0
    assert (await session.get(CifValor, (luz.id, DIC))) is None


@pytest.mark.parametrize(
    "periodo, esperado",
    [
        (date(2026, 2, 1), 0),
        (date(2026, 3, 1), 100_000),
        (date(2036, 2, 1), 100_000),
        (date(2036, 3, 1), 0),
    ],
)
async def test_depreciacion_lineal_del_horno(session, periodo, esperado):
    horno = await _horno(session)
    assert cif_service.depreciacion_en(horno, periodo) == esperado


async def test_depreciacion_se_corta_con_la_baja(session):
    horno = await _horno(session, fecha_baja=date(2026, 10, 20))

    assert cif_service.depreciacion_en(horno, date(2026, 10, 1)) == 100_000
    assert cif_service.depreciacion_en(horno, date(2026, 11, 1)) == 0
    assert cif_service.meses_restantes(horno, date(2026, 10, 1)) == 0


async def test_horas_normales_por_defecto_desde_la_mano_de_obra(session):
    personas = [Personal(nombre=f"P{i}") for i in range(8)]
    session.add_all(personas)
    session.add(ManoObraPeriodo(periodo=DIC, sueldo_bruto_promedio=1, pct_cargas=0, pct_sac=0, pct_vacaciones=0))
    await session.flush()
    session.add_all(PersonalHoras(personal_id=p.id, periodo=DIC, horas=160) for p in personas)
    await session.commit()

    mes = await cif_service.resolver(session, DIC)

    assert mes.horas_normales == 1280
    assert mes.horas_normales_guardadas is False


async def test_sin_horas_la_tasa_es_cero(session):
    await _importe(session, await _item(session, "Alquiler"), DIC, 3_000_000)
    await session.commit()

    mes = await cif_service.resolver(session, DIC)

    assert mes.tasa_hora == 0
    assert not mes.configurado


# ── 2.2 · uso en el costeo ─────────────────────────────────────────────────

async def _producto(session, **overrides):
    datos = dict(
        codigo="P1", categoria="PANADERIA", nombre="Pan", utilidad=30, precio_actual=1000,
        unidad_medida="UN", lote_produccion=100, tiempo_produccion=180, responsable="Panaderia",
        is_producto=True, habilitado=True, prioridad=10,
    )
    datos.update(overrides)
    producto = Productos(**datos)
    session.add(producto)
    await session.commit()
    return producto


async def test_motor_clasico_absorbe_el_cif(client, session):
    await _mes_spec(session)
    producto = await _producto(session)

    body = (await client.get(f"/costos/costos_materia_prima/{producto.id}")).json()

    assert body["tasa_cif_hora"] == 5_507.81
    assert body["horas_mo_lote"] == 3
    assert body["costo_lote_fab"] == 16_523.44
    assert body["costo_unitario_fab"] == 165.23
    assert "Costos de fábrica sin configurar" not in body["pendientes_costeo"]
    # Lotes que entran en 1.280 horas normales y utilidad después del CIF y la
    # depreciación del mes.
    assert body["lotes_mensuales"] == 426
    assert body["total_utilidad_mensual"] == round(body["prod_utilidad_mensual"] - 7_050_000, 2)


async def test_motor_clasico_sin_cif(client, session):
    producto = await _producto(session)

    body = (await client.get(f"/costos/costos_materia_prima/{producto.id}")).json()

    assert body["costo_lote_fab"] == 0
    assert body["lotes_mensuales"] == 0
    assert "Costos de fábrica sin configurar" in body["pendientes_costeo"]


async def test_un_producto_sin_tiempo_no_rompe_el_reporte(client, session):
    await _mes_spec(session)
    await _producto(session, tiempo_produccion=0)

    response = await client.get("/costos/costos_materia_prima")

    assert response.status_code == 200
    assert response.json()[0]["lotes_mensuales"] == 0


async def test_precio_productos_usa_el_cif(client, session):
    await _mes_spec(session)
    producto = await _producto(session)

    from app.services import costeo_service

    filas = {f["producto_id"]: f for f in await costeo_service.get_precio_productos(session)}

    assert filas[producto.id]["costo_unitario_fab"] == 165.23
    assert filas[producto.id]["costo_unitario_fab_new"] == 165.23


# ── 3.1 · API ──────────────────────────────────────────────────────────────

async def test_api_guardar_importes_y_horas(client, session):
    alquiler = await _item(session, "Alquiler", "INMUEBLE")
    await session.commit()

    response = await client.put(
        "/costos/configuracion/cif", params={"periodo": "2026-12"},
        json={"importes": [{"cif_item_id": alquiler.id, "importe": 3_000_000}], "horas_normales_mes": 1000},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total_cif"] == 3_000_000
    assert body["horas_normales"] == 1000 and body["horas_normales_guardadas"] is True
    assert body["tasa_hora"] == 3000
    assert body["items"][0]["estimado"] is False

    vuelta = await client.put(
        "/costos/configuracion/cif", params={"periodo": "2026-12"},
        json={"importes": [], "horas_normales_mes": None},
    )
    assert vuelta.json()["horas_normales_guardadas"] is False
    assert vuelta.json()["horas_normales"] == 0

    enero = (await client.get("/costos/configuracion/cif", params={"periodo": "2027-01"})).json()
    assert enero["items"][0]["estimado"] is True


async def test_api_alta_edicion_y_desactivacion_de_items(client, session):
    gasto = ItemGasto(nombre="Gas")
    session.add(gasto)
    await session.commit()

    creado = await client.post(
        "/costos/configuracion/cif/items",
        json={"nombre": " Gas ", "categoria": "SERVICIOS", "item_gasto_id": gasto.id},
    )
    assert creado.status_code == 201
    assert creado.json()["nombre"] == "Gas"

    editado = await client.put(
        f"/costos/configuracion/cif/items/{creado.json()['id']}",
        json={"nombre": "Gas natural", "categoria": "SERVICIOS", "activo": False},
    )
    assert editado.status_code == 200
    assert editado.json()["activo"] is False and editado.json()["item_gasto_id"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"nombre": "X", "categoria": "INVENTADA"},
        {"nombre": ""},
        {"nombre": "X", "item_gasto_id": 999},
    ],
)
async def test_api_item_invalido(client, session, payload):
    response = await client.post("/costos/configuracion/cif/items", json=payload)
    assert response.status_code == 400


async def test_api_importe_negativo_o_horas_cero(client, session):
    item = await _item(session, "Alquiler")
    await session.commit()

    negativo = await client.put(
        "/costos/configuracion/cif", json={"importes": [{"cif_item_id": item.id, "importe": -1}]}
    )
    horas = await client.put("/costos/configuracion/cif", json={"importes": [], "horas_normales_mes": 0})
    inexistente = await client.put(
        "/costos/configuracion/cif", json={"importes": [{"cif_item_id": 999, "importe": 1}]}
    )

    assert negativo.status_code == horas.status_code == inexistente.status_code == 400


def _bien_json(**overrides):
    datos = {"nombre": "Horno", "valor_compra": 12_000_000, "valor_residual": 0,
             "vida_util_meses": 120, "fecha_alta": "2026-03-15"}
    datos.update(overrides)
    return datos


async def test_api_alta_y_baja_de_bien(client, session):
    maquina = (await client.post("/costos/maquinas", json={
        "codigo": "HR1", "nombre": "Horno rotativo", "tipo": "HORNO", "capacidad": 18,
        "capacidad_unidad": "BANDEJAS",
    })).json()

    creado = await client.post("/costos/configuracion/bienes", json=_bien_json(maquina_id=maquina["id"]))
    assert creado.status_code == 201, creado.text
    assert creado.json()["depreciacion_mes"] == 100_000
    assert creado.json()["meses_restantes"] == 110

    assert (await client.get(f"/costos/maquinas/{maquina['id']}")).json()["bien_id"] == creado.json()["id"]

    baja = await client.put(
        f"/costos/configuracion/bienes/{creado.json()['id']}",
        json=_bien_json(maquina_id=maquina["id"], fecha_baja="2026-11-30"),
    )
    assert baja.status_code == 200
    assert baja.json()["depreciacion_mes"] == 0

    noviembre = (await client.get("/costos/configuracion/bienes", params={"periodo": "2026-11"})).json()
    assert noviembre[0]["depreciacion_mes"] == 100_000

    otro = await client.post("/costos/configuracion/bienes", json=_bien_json(nombre="Otro", maquina_id=maquina["id"]))
    assert otro.status_code == 400


@pytest.mark.parametrize(
    "cambio",
    [
        {"vida_util_meses": 0},
        {"valor_residual": 13_000_000},
        {"fecha_baja": "2026-01-01"},
        {"maquina_id": 999},
    ],
)
async def test_api_bien_invalido(client, session, cambio):
    response = await client.post("/costos/configuracion/bienes", json=_bien_json(**cambio))
    assert response.status_code == 400


# ── 3.2 · máquinas ─────────────────────────────────────────────────────────

async def test_la_maquina_ignora_la_tarifa(client, session):
    creada = await client.post("/costos/maquinas", json={
        "codigo": "AM1", "nombre": "Amasadora", "tipo": "AMASADORA", "capacidad": 60,
        "capacidad_unidad": "KG", "tarifa_hora": 1200,
    })
    assert creada.status_code == 201
    assert creada.json()["tarifa_hora"] == 0
    assert creada.json()["bien_id"] is None

    editada = await client.put(f"/costos/maquinas/{creada.json()['id']}", json={
        "codigo": "AM1", "nombre": "Amasadora", "tipo": "AMASADORA", "capacidad": 60,
        "capacidad_unidad": "KG", "tarifa_hora": 5000,
    })
    assert editada.json()["tarifa_hora"] == 0
