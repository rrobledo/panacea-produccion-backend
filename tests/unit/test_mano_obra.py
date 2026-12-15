"""mano-obra-configurable: costo por hora de la planta por mes.

Ver openspec/changes/mano-obra-configurable/{specs/costos-mano-obra/spec.md,
design.md} en el repo `panacea-produccion`.
"""

from datetime import date

import pytest

from app.models.insumos import Insumos
from app.models.mano_obra import ManoObraPeriodo, Personal, PersonalHoras
from app.models.procesos import Proceso, ProcesoLinea
from app.models.productos import Productos
from app.services import costeo_grafo_service, mano_obra_service

NOV = date(2026, 11, 1)
DIC = date(2026, 12, 1)


@pytest.fixture(autouse=True)
def _hoy(monkeypatch):
    monkeypatch.setattr(mano_obra_service, "hoy", lambda: date(2026, 12, 9))


async def _personas(session, n, activo=True):
    personas = [Personal(nombre=f"Persona {i}", activo=activo) for i in range(n)]
    session.add_all(personas)
    await session.flush()
    return personas


async def _mes(session, periodo, sueldo=1_200_000, cargas=28.8, sac=8.33, vac=0):
    session.add(
        ManoObraPeriodo(
            periodo=periodo, sueldo_bruto_promedio=sueldo, pct_cargas=cargas, pct_sac=sac, pct_vacaciones=vac
        )
    )


async def _horas(session, personas, periodo, horas=160):
    session.add_all(PersonalHoras(personal_id=p.id, periodo=periodo, horas=horas) for p in personas)


# ── 2.1 · resolución del mes ───────────────────────────────────────────────

async def test_ejemplo_del_spec(session):
    personas = await _personas(session, 8)
    await _mes(session, DIC)
    await _horas(session, personas, DIC)
    await session.commit()

    mes = await mano_obra_service.resolver(session, DIC)

    assert round(mes.costo_empresa_persona, 2) == 1_645_560
    assert mes.horas_totales == 1280
    assert round(mes.costo_hora, 2) == 10_284.75
    assert mes.configurado and not mes.copiado


async def test_valores_por_defecto_sin_datos(session):
    mes = await mano_obra_service.resolver(session, DIC)

    assert mes.pct_cargas == 28.82
    assert mes.pct_sac == 8.33
    assert mes.pct_vacaciones == 0
    assert mes.sueldo_bruto_promedio == 0
    assert not mes.configurado
    assert mes.costo_hora == 0


async def test_el_mes_sin_datos_copia_el_anterior(session):
    personas = await _personas(session, 2)
    await _mes(session, NOV, sueldo=1_000_000)
    await _horas(session, personas, NOV, horas=150)
    await session.commit()

    mes = await mano_obra_service.resolver(session, DIC)

    assert mes.copiado
    assert mes.sueldo_bruto_promedio == 1_000_000
    assert [p.horas for p in mes.personas] == [150, 150]
    assert all(p.copiado for p in mes.personas)


async def test_guardar_un_mes_no_toca_el_anterior(session):
    personas = await _personas(session, 1)
    await _mes(session, NOV, sueldo=1_000_000)
    await _horas(session, personas, NOV, horas=150)
    await session.commit()

    await mano_obra_service.guardar(session, DIC, 2_000_000, 30, 8.33, 0, [(personas[0].id, 120)])

    nov = await mano_obra_service.resolver(session, NOV)
    dic = await mano_obra_service.resolver(session, DIC)
    assert nov.sueldo_bruto_promedio == 1_000_000 and nov.personas[0].horas == 150
    assert dic.sueldo_bruto_promedio == 2_000_000 and dic.personas[0].horas == 120
    assert not dic.copiado and not dic.personas[0].copiado


async def test_persona_desactivada(session):
    activa, baja = await _personas(session, 2)
    await _mes(session, NOV)
    await _horas(session, [activa, baja], NOV)
    await session.commit()
    baja.activo = False
    await session.commit()

    nov = await mano_obra_service.resolver(session, NOV)
    dic = await mano_obra_service.resolver(session, DIC)

    assert nov.horas_totales == 320
    assert [p.personal_id for p in dic.personas] == [activa.id]


async def test_sin_horas_el_costo_por_hora_es_cero(session):
    await _personas(session, 2)
    await _mes(session, DIC)
    await session.commit()

    mes = await mano_obra_service.resolver(session, DIC)

    assert mes.costo_hora == 0
    assert not mes.configurado


# ── 2.2 · uso en el costeo ─────────────────────────────────────────────────

async def _spec_dic(session):
    personas = await _personas(session, 8)
    await _mes(session, DIC)
    await _horas(session, personas, DIC)
    await session.commit()


async def _producto(session, **overrides):
    defaults = dict(
        codigo="P1", categoria="PANADERIA", nombre="Pan", utilidad=30, precio_actual=1000,
        unidad_medida="UN", lote_produccion=100, tiempo_produccion=180, responsable="Panaderia",
        is_producto=True, habilitado=True, prioridad=10,
    )
    defaults.update(overrides)
    producto = Productos(**defaults)
    session.add(producto)
    await session.commit()
    return producto


async def test_motor_clasico_usa_el_costo_por_hora(client, session):
    await _spec_dic(session)
    producto = await _producto(session)

    body = (await client.get(f"/costos/costos_materia_prima/{producto.id}")).json()

    assert body["costo_lote_mo"] == 30_854.25
    assert body["costo_unitario_mo"] == 308.54
    assert "Mano de obra sin configurar" not in body["pendientes_costeo"]


async def test_motor_clasico_sin_configurar(client, session):
    producto = await _producto(session)

    body = (await client.get(f"/costos/costos_materia_prima/{producto.id}")).json()

    assert body["costo_lote_mo"] == 0
    assert "Mano de obra sin configurar" in body["pendientes_costeo"]


async def _proceso_48_minutos(session):
    harina = Insumos(nombre="Harina", unidad_medida="KG", cantidad=0, precio=0, presentacion_cantidad=1)
    masa = await _producto(session, codigo="M", nombre="Masa", naturaleza="SEMIELABORADO",
                           unidad_base="KG", is_producto=False)
    session.add(harina)
    await session.flush()
    proceso = Proceso(
        codigo="ELAB", version=1, nombre="Elab", tipo="ELABORACION", responsable="Panaderia",
        lote_referencia=10, lote_unidad="KG", minutos_setup=0, vigente_desde=date(2026, 1, 1),
    )
    session.add(proceso)
    await session.flush()
    session.add_all([
        ProcesoLinea(proceso_id=proceso.id, rol="ENTRADA", insumo_id=harina.id, cantidad=10,
                     unidad="KG", minutos_directos=48, orden=0),
        ProcesoLinea(proceso_id=proceso.id, rol="SALIDA", producto_id=masa.id, cantidad=10,
                     unidad="KG", orden=1),
    ])
    await session.commit()
    return masa


async def test_motor_de_procesos_usa_el_costo_por_hora(session):
    await _spec_dic(session)
    masa = await _proceso_48_minutos(session)

    costo = await costeo_grafo_service.costo_de_articulo(session, masa.id)

    assert round(costo.costo_mano_obra, 2) == 8_227.80
    assert round(costo.costo_unitario, 2) == 822.78
    assert "Mano de obra sin configurar" not in costo.pendientes


async def test_motor_de_procesos_sin_configurar(session):
    masa = await _proceso_48_minutos(session)

    costo = await costeo_grafo_service.costo_de_articulo(session, masa.id)

    assert costo.costo_mano_obra == 0
    # Los costos de fábrica tampoco están cargados en este test.
    assert costo.pendientes == ["Mano de obra sin configurar", "Costos de fábrica sin configurar"]


async def test_con_motor_grafo_la_mano_de_obra_sin_configurar_no_vuelve_al_clasico(
    client, session, monkeypatch
):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "motor_grafo", True)
    masa = await _proceso_48_minutos(session)

    body = (await client.get(f"/costos/costos_materia_prima/{masa.id}")).json()

    assert body["costeo_por_capas"] is True
    assert body["pendientes_costeo"] == ["Mano de obra sin configurar", "Costos de fábrica sin configurar", "Porcentajes sin configurar"]


# ── 3.1 · API ──────────────────────────────────────────────────────────────

async def test_api_get_de_un_mes_copiado(client, session):
    personas = await _personas(session, 1)
    await _mes(session, NOV)
    await _horas(session, personas, NOV)
    await session.commit()

    body = (await client.get("/costos/configuracion/mano-obra", params={"periodo": "2026-12"})).json()

    assert body["periodo"] == "2026-12-01"
    assert body["copiado"] is True
    assert body["configurado"] is True
    assert body["personas"][0]["copiado"] is True
    assert body["costo_hora"] == round(1_645_560 / 160, 2)


async def test_api_put_crea_el_mes_sin_tocar_el_anterior(client, session):
    personas = await _personas(session, 2)
    await _mes(session, NOV)
    await _horas(session, personas, NOV)
    await session.commit()

    response = await client.put(
        "/costos/configuracion/mano-obra",
        params={"periodo": "2026-12"},
        json={
            "sueldo_bruto_promedio": 1_000_000, "pct_cargas": 30, "pct_sac": 10, "pct_vacaciones": 0,
            "horas": [{"personal_id": personas[0].id, "horas": 100}, {"personal_id": personas[1].id, "horas": 100}],
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["copiado"] is False
    assert body["costo_hora"] == 14_000
    nov = (await client.get("/costos/configuracion/mano-obra", params={"periodo": "2026-11"})).json()
    assert nov["sueldo_bruto_promedio"] == 1_200_000
    assert nov["horas_totales"] == 320


async def test_api_sin_periodo_usa_el_mes_en_curso(client, session):
    body = (await client.get("/costos/configuracion/mano-obra")).json()
    assert body["periodo"] == "2026-12-01"


async def test_api_alta_y_desactivacion_de_personal(client, session):
    creado = await client.post("/costos/configuracion/mano-obra/personal", json={"nombre": " Ana "})
    assert creado.status_code == 201
    assert creado.json()["nombre"] == "Ana" and creado.json()["activo"] is True

    editado = await client.put(
        f"/costos/configuracion/mano-obra/personal/{creado.json()['id']}", json={"nombre": "Ana", "activo": False}
    )
    assert editado.status_code == 200
    assert editado.json()["activo"] is False

    body = (await client.get("/costos/configuracion/mano-obra")).json()
    assert body["personas"] == []


async def test_api_personal_inexistente(client, session):
    response = await client.put("/costos/configuracion/mano-obra/personal/999", json={"nombre": "X"})
    assert response.status_code == 404


@pytest.mark.parametrize("periodo", ["2026-13", "diciembre", "2026"])
async def test_api_periodo_invalido(client, session, periodo):
    response = await client.get("/costos/configuracion/mano-obra", params={"periodo": periodo})
    assert response.status_code == 400


@pytest.mark.parametrize(
    "cambio", [{"pct_cargas": -1}, {"pct_sac": 201}, {"sueldo_bruto_promedio": -5}]
)
async def test_api_valores_invalidos(client, session, cambio):
    payload = {"sueldo_bruto_promedio": 1, "pct_cargas": 1, "pct_sac": 1, "pct_vacaciones": 0, "horas": []}
    payload.update(cambio)
    response = await client.put("/costos/configuracion/mano-obra", params={"periodo": "2026-12"}, json=payload)
    assert response.status_code == 400


async def test_api_horas_negativas_o_de_personal_inexistente(client, session):
    base = {"sueldo_bruto_promedio": 1, "pct_cargas": 1, "pct_sac": 1, "pct_vacaciones": 0}
    personas = await _personas(session, 1)
    await session.commit()

    negativas = await client.put(
        "/costos/configuracion/mano-obra", params={"periodo": "2026-12"},
        json={**base, "horas": [{"personal_id": personas[0].id, "horas": -1}]},
    )
    inexistente = await client.put(
        "/costos/configuracion/mano-obra", params={"periodo": "2026-12"},
        json={**base, "horas": [{"personal_id": 999, "horas": 10}]},
    )

    assert negativas.status_code == 400
    assert inexistente.status_code == 400
