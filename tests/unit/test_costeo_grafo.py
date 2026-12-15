"""F6 de masa-procesos-y-maquinaria: costeo por capas y costos conjuntos.

Ver openspec/changes/masa-procesos-y-maquinaria/{specs/reportes-costos/spec.md,
design.md D7 y D14} en el repo `panacea-produccion`.
"""

from datetime import date, datetime, timezone

from sqlalchemy import select

from app.models.centro_trabajo import CentroTrabajo
from app.models.insumos import Insumos
from app.models.maquinaria import Maquina, ProcesoOperacion
from app.models.ordenes_produccion import OrdenProduccion, ProductoFabricado
from app.models.procesos import Proceso, ProcesoLinea
from app.models.productos import Productos
from app.models.ubicacion import Ubicacion
from app.services import costeo_grafo_service
from tests.unit.mano_obra_helpers import configurar_mano_obra

FECHA = date(2026, 8, 25)


async def _make_producto(session, **overrides):
    defaults = dict(
        codigo="C1", categoria="PANADERIA", nombre="Producto", utilidad=30, precio_actual=1000,
        unidad_medida="UN", lote_produccion=100, tiempo_produccion=0, responsable="Panaderia",
        is_producto=True, habilitado=True, prioridad=10,
        naturaleza="TERMINADO", unidad_base="UN", vendible=True,
    )
    defaults.update(overrides)
    producto = Productos(**defaults)
    session.add(producto)
    await session.commit()
    await session.refresh(producto)
    return producto


async def _make_insumo(session, **overrides):
    # Presentación de 1 kg: el `precio` de estos tests es el de un kilo. La
    # `cantidad` (100.000) es stock y no interviene en el costo.
    defaults = dict(nombre="Harina", unidad_medida="KG", cantidad=100000, precio=780, presentacion_cantidad=1)
    defaults.update(overrides)
    insumo = Insumos(**defaults)
    session.add(insumo)
    await session.commit()
    await session.refresh(insumo)
    return insumo


async def _make_centro(session, nombre="Panaderia", tarifa=4500):
    """Centro de trabajo y mano de obra del mes con costo por hora = `tarifa`.

    La tarifa del centro ya no interviene (mano-obra-configurable): una persona
    con 100 horas y un sueldo de 100 × tarifa, sin cargas, da esa tarifa.
    """
    centro = CentroTrabajo(nombre=nombre, horas_turno=6, habilitado=True)
    session.add(centro)
    if tarifa:
        await configurar_mano_obra(session, costo_hora=tarifa)
    await session.commit()
    return centro


async def _make_proceso(session, codigo, tipo, lote, lineas, responsable="Panaderia", unidad="KG"):
    proceso = Proceso(
        codigo=codigo, version=1, nombre=f"Proceso {codigo}", tipo=tipo, responsable=responsable,
        lote_referencia=lote, lote_unidad=unidad, minutos_setup=0, vigente_desde=FECHA,
    )
    proceso.lineas = [ProcesoLinea(**linea) for linea in lineas]
    session.add(proceso)
    await session.commit()
    await session.refresh(proceso)
    return proceso


# ── 7.3 · costo del semielaborado por unidad ────────────────────────────────

async def test_costo_de_la_masa_por_kilo(session):
    await _make_centro(session)
    harina = await _make_insumo(session, nombre="Harina", precio=780)
    sal = await _make_insumo(session, nombre="Sal", precio=520)
    masa = await _make_producto(session, codigo="CM", nombre="Masa de francés", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    await _make_proceso(session, "ELAB-C", "ELABORACION", 162, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="ENTRADA", insumo_id=sal.id, cantidad=2, unidad="KG", orden=1),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=162, unidad="KG", orden=2),
    ])

    costo = await costeo_grafo_service.costo_de_articulo(session, masa.id)

    # 100 × 780 + 2 × 520 = 79.040 sobre 162 kg.
    assert round(costo.costo_insumos, 2) == 79040.0
    assert round(costo.costo_unitario, 4) == round(79040 / 162, 4)


async def test_el_semielaborado_entra_calculado_no_aplanado(session):
    await _make_centro(session)
    harina = await _make_insumo(session, precio=780)
    masa = await _make_producto(session, codigo="CM2", nombre="Masa", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    pan = await _make_producto(session, codigo="CP2", nombre="Pan", unidad_base="KG")
    await _make_proceso(session, "ELAB-C2", "ELABORACION", 100, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=100, unidad="KG", orden=1),
    ])
    await _make_proceso(session, "DIV-C2", "DIVISION", 100, [
        dict(rol="ENTRADA", producto_id=masa.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=pan.id, cantidad=100, unidad="KG", orden=1),
    ])

    costo = await costeo_grafo_service.costo_de_articulo(session, pan.id)

    assert [d["tipo"] for d in costo.detalle] == ["SEMIELABORADO"]
    assert costo.detalle[0]["nombre"] == "Masa"
    # 100 kg de masa a 780 el kilo de harina: el costo viaja entero.
    assert round(costo.costo_insumos, 2) == 78000.0


async def test_cambiar_el_precio_del_insumo_recostea_todo_lo_que_lo_consume(session):
    await _make_centro(session)
    harina = await _make_insumo(session, precio=780)
    masa = await _make_producto(session, codigo="CM3", nombre="Masa", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    pan = await _make_producto(session, codigo="CP3", nombre="Pan", unidad_base="KG")
    await _make_proceso(session, "ELAB-C3", "ELABORACION", 100, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=100, unidad="KG", orden=1),
    ])
    await _make_proceso(session, "DIV-C3", "DIVISION", 100, [
        dict(rol="ENTRADA", producto_id=masa.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=pan.id, cantidad=100, unidad="KG", orden=1),
    ])
    antes = (await costeo_grafo_service.costo_de_articulo(session, pan.id)).costo_unitario

    harina.precio = 1560
    await session.commit()
    despues = (await costeo_grafo_service.costo_de_articulo(session, pan.id)).costo_unitario

    # Sin editar ningún producto: el costo sube porque la masa subió.
    assert round(despues, 4) == round(antes * 2, 4)


# ── 7.4 y 7.6 · dos ramas de la misma masa cuestan distinto ────────────────

async def test_dos_ramas_con_distinto_tiempo_cuestan_distinto(session):
    await _make_centro(session, tarifa=4500)
    harina = await _make_insumo(session, precio=780)
    masa = await _make_producto(session, codigo="CM4", nombre="Masa", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    frances = await _make_producto(session, codigo="CF4", nombre="Francés", unidad_base="KG")
    pebete = await _make_producto(session, codigo="CB4", nombre="Pebete", unidad_base="UN")
    await _make_proceso(session, "ELAB-C4", "ELABORACION", 100, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=100, unidad="KG", orden=1),
    ])
    await _make_proceso(session, "DIV-CF4", "DIVISION", 100, [
        dict(rol="ENTRADA", producto_id=masa.id, cantidad=100, unidad="KG", minutos_directos=90, orden=0),
        dict(rol="SALIDA", producto_id=frances.id, cantidad=100, unidad="KG", orden=1),
    ])
    await _make_proceso(session, "DIV-CB4", "DIVISION", 100, [
        dict(rol="ENTRADA", producto_id=masa.id, cantidad=100, unidad="KG", minutos_directos=150, orden=0),
        dict(rol="SALIDA", producto_id=pebete.id, cantidad=100, unidad="UN", orden=1),
    ])

    costo_frances = await costeo_grafo_service.costo_de_articulo(session, frances.id)
    costo_pebete = await costeo_grafo_service.costo_de_articulo(session, pebete.id)

    # Misma masa, mismo costo de insumos; distinto tiempo de formado.
    assert costo_frances.costo_insumos == costo_pebete.costo_insumos
    assert round(costo_frances.costo_mano_obra, 2) == round(90 / 60 * 4500, 2)
    assert round(costo_pebete.costo_mano_obra, 2) == round(150 / 60 * 4500, 2)
    assert costo_pebete.costo_total > costo_frances.costo_total


async def _division(session, sufijo, salidas, tipo="DIVISION", lote=162):
    """Una división de `lote` kg de masa en productos por unidad."""
    masa = await _make_producto(session, codigo=f"M{sufijo}", nombre="Masa", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    productos = []
    lineas = [dict(rol="ENTRADA", producto_id=masa.id, cantidad=lote, unidad="KG", orden=0)]
    for i, salida in enumerate(salidas, start=1):
        producto = await _make_producto(session, codigo=f"P{sufijo}{i}", nombre=f"Pan {i}", unidad_base="UN")
        productos.append(producto)
        lineas.append({"rol": "SALIDA", "cantidad": 0, "unidad": "UN", "orden": i, **salida, "producto_id": producto.id})
    proceso = await _make_proceso(session, f"DIV-{sufijo}", tipo, lote, lineas)
    return proceso, productos


def _mo_unitaria(costo):
    return costo.costo_mano_obra / costo.cantidad_buena


async def test_el_formado_es_del_lote_de_cada_salida_y_se_reparte_por_unidad(session):
    await _make_centro(session, tarifa=6000)
    _, (grande, chico) = await _division(session, "FO", [
        dict(gramaje_g=360, minutos_directos=90), dict(gramaje_g=180, minutos_directos=180),
    ])

    costo_grande = await costeo_grafo_service.costo_de_articulo(session, grande.id)
    costo_chico = await costeo_grafo_service.costo_de_articulo(session, chico.id)

    # Cada uno paga sólo su formado, sobre las piezas de su lote: 450 y 900.
    assert costo_grande.minutos_mano_obra == 90
    assert costo_chico.minutos_mano_obra == 180
    assert round(_mo_unitaria(costo_grande), 4) == round(9000 / 450, 4)
    assert round(_mo_unitaria(costo_chico), 4) == round(18000 / 900, 4)


async def test_los_minutos_por_unidad_cuentan_piezas_y_no_kilos(session):
    await _make_centro(session, tarifa=6000)
    proceso, (grande, chico) = await _division(session, "MU", [dict(gramaje_g=360), dict(gramaje_g=180)])
    session.add(ProcesoOperacion(
        proceso_id=proceso.id, orden=0, nombre="Formado", maquina_tipo="MESA",
        minutos_por_bacha=0, minutos_por_unidad=1, requiere_operario=True,
    ))
    await session.commit()

    costo_grande = await costeo_grafo_service.costo_de_articulo(session, grande.id)
    costo_chico = await costeo_grafo_service.costo_de_articulo(session, chico.id)

    # Un minuto a $100 por pieza, pese lo que pese.
    assert costo_grande.minutos_mano_obra == 450
    assert round(_mo_unitaria(costo_grande), 4) == 100
    assert round(_mo_unitaria(costo_chico), 4) == 100


async def test_una_cantidad_en_kilos_no_deja_el_costo_por_kilo(session):
    await _make_centro(session, tarifa=6000)
    _, (pan,) = await _division(session, "KG", [dict(gramaje_g=360, cantidad=162, unidad="KG", minutos_directos=90)])

    costo = await costeo_grafo_service.costo_de_articulo(session, pan.id)

    assert round(costo.cantidad_buena, 4) == 450
    assert round(_mo_unitaria(costo), 4) == 20


async def test_una_cantidad_en_kilos_sin_gramaje_queda_pendiente(session):
    await _make_centro(session, tarifa=6000)
    _, (pan,) = await _division(session, "SG", [dict(cantidad=162, unidad="KG")])

    costo = await costeo_grafo_service.costo_de_articulo(session, pan.id)

    assert costo.cantidad_buena == 0
    assert any("falta el gramaje" in p for p in costo.pendientes)


async def test_el_formado_de_un_coproducto_no_se_reparte_con_los_otros(session):
    await _make_centro(session, tarifa=6000)
    proceso, (cuadrado, disco) = await _division(session, "CO", [
        dict(rol="COPRODUCTO", gramaje_g=100, cantidad=30, minutos_directos=30),
        dict(rol="COPRODUCTO", gramaje_g=100, cantidad=10),
    ], tipo="FRACCIONAMIENTO", lote=4)
    session.add(ProcesoOperacion(
        proceso_id=proceso.id, orden=0, nombre="Corte", maquina_tipo="MESA",
        minutos_por_bacha=0, minutos_por_unidad=1, requiere_operario=True,
    ))
    await session.commit()

    costo_cuadrado = await costeo_grafo_service.costo_de_articulo(session, cuadrado.id)
    costo_disco = await costeo_grafo_service.costo_de_articulo(session, disco.id)

    # 40 minutos de corte por peso (30 y 10); los 30 de formado, sólo del primero.
    assert round(costo_cuadrado.minutos_mano_obra, 4) == 60
    assert round(costo_disco.minutos_mano_obra, 4) == 10


async def test_la_fermentacion_no_suma_mano_de_obra_ni_cif(session):
    await _make_centro(session, tarifa=4500)
    harina = await _make_insumo(session, precio=780)
    masa = await _make_producto(session, codigo="CM5", nombre="Masa", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    proceso = await _make_proceso(session, "ELAB-C5", "ELABORACION", 100, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=100, unidad="KG", orden=1),
    ])
    session.add(Maquina(
        codigo="CAM", nombre="Cámara", tipo="CAMARA", capacidad=12, capacidad_unidad="CARROS",
        minutos_setup=0, minutos_limpieza=0, tarifa_hora=600, area="Panaderia", estado="ACTIVA",
    ))
    await session.commit()
    session.add(ProcesoOperacion(
        proceso_id=proceso.id, orden=0, nombre="Fermentación", maquina_tipo="CAMARA",
        minutos_por_bacha=90, minutos_por_unidad=0, requiere_operario=False,
    ))
    await session.commit()

    costo = await costeo_grafo_service.costo_de_articulo(session, masa.id)

    # 9 bachas de 12 carros para 100 unidades sin operario: ni mano de obra ni
    # CIF, y la tarifa de la cámara ya no cuesta nada (cif-y-depreciacion: la
    # máquina entra por su depreciación).
    assert costo.minutos_mano_obra == 0
    assert costo.costo_mano_obra == 0
    assert costo.costo_cif == 0
    assert costo.costo_total == costo.costo_insumos


# ── 7.7 y 7.8 · reparto del costo conjunto por peso ────────────────────────

async def test_el_reparto_por_peso_absorbe_el_residuo_sin_valor(session):
    await _make_centro(session, tarifa=0)
    plancha_insumo = await _make_insumo(session, nombre="Mezcla", precio=3000)
    plancha = await _make_producto(session, codigo="CB", nombre="Plancha", is_producto=False,
                                   naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    cuadrado = await _make_producto(session, codigo="CQ", nombre="Cuadrado", unidad_base="UN")
    disco = await _make_producto(session, codigo="CD", nombre="Disco", unidad_base="UN")
    recorte = await _make_producto(session, codigo="CR", nombre="Recorte", unidad_base="KG",
                                   naturaleza="RESIDUO", vendible=False)

    await _make_proceso(session, "ELAB-CB", "ELABORACION", 6, [
        dict(rol="ENTRADA", insumo_id=plancha_insumo.id, cantidad=6, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=plancha.id, cantidad=6, unidad="KG", orden=1),
    ])
    await _make_proceso(session, "FRAC-CB", "FRACCIONAMIENTO", 6, [
        dict(rol="ENTRADA", producto_id=plancha.id, cantidad=6, unidad="KG", orden=0),
        dict(rol="COPRODUCTO", producto_id=cuadrado.id, cantidad=48, gramaje_g=90, orden=1),
        dict(rol="COPRODUCTO", producto_id=disco.id, cantidad=12, gramaje_g=100, orden=2),
        dict(rol="RESIDUO", producto_id=recorte.id, cantidad=0.48, unidad="KG", orden=3),
    ])

    costo_cuadrado = await costeo_grafo_service.costo_de_articulo(session, cuadrado.id)
    costo_disco = await costeo_grafo_service.costo_de_articulo(session, disco.id)

    # 4,32 kg de cuadrados y 1,20 de discos sobre 5,52 kg de salida útil: el
    # recorte de 0,48 kg no recibe costo, se absorbe entre los dos.
    total = costo_cuadrado.costo_total + costo_disco.costo_total
    assert round(total, 2) == round(6 * 3000, 2)
    assert round(costo_cuadrado.costo_total / total, 4) == round(4.32 / 5.52, 4)


# ── 7.11 · desvío de merma ──────────────────────────────────────────────────

async def test_el_desvio_compara_la_merma_real_contra_la_declarada(client, session):
    masa = await _make_producto(session, codigo="CDM", nombre="Masa", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    await _make_proceso(session, "ELAB-CDM", "ELABORACION", 100, [
        dict(rol="SALIDA", producto_id=masa.id, cantidad=100, unidad="KG", merma_pct=2, orden=0),
    ])
    ubicacion = Ubicacion(nombre="Cámara")
    orden = OrdenProduccion(
        codigo="260101-01", fecha_fabricacion=FECHA, responsable="Panaderia", estado="FINALIZADA",
        fecha_creacion=datetime.now(timezone.utc),
    )
    session.add_all([ubicacion, orden])
    await session.commit()
    session.add(ProductoFabricado(
        orden_id=orden.id, producto_id=masa.id, cantidad_fabricada=90,
        ubicacion_id=ubicacion.id, cantidad_desperdicio=10, fecha=datetime.now(timezone.utc),
    ))
    await session.commit()

    response = await client.get("/costos/desvio-merma")

    assert response.status_code == 200
    fila = response.json()[0]
    # 10 de 100 es 10 % real contra 2 % declarado: 8 puntos de desvío.
    assert fila["merma_real_pct"] == 10.0
    assert fila["merma_declarada_pct"] == 2.0
    assert fila["desvio_pct"] == 8.0


# ── 7.1 · centro de trabajo ─────────────────────────────────────────────────

async def test_alta_y_edicion_de_centro_de_trabajo(client, session):
    await configurar_mano_obra(session, costo_hora=4500)
    creado = await client.post(
        "/costos/centros-trabajo",
        json={"nombre": "Panaderia", "tarifa_hora": 1, "horas_turno": 6, "habilitado": True},
    )
    assert creado.status_code == 201

    editado = await client.put(
        f"/costos/centros-trabajo/{creado.json()['id']}",
        json={"nombre": "Panaderia", "tarifa_hora": 5000, "horas_turno": 8, "habilitado": True},
    )
    assert editado.status_code == 200
    # La tarifa enviada se ignora: es el costo por hora de la planta.
    assert editado.json()["tarifa_hora"] == 4500
    assert editado.json()["horas_turno"] == 8

    listado = (await client.get("/costos/centros-trabajo")).json()
    assert [c["tarifa_hora"] for c in listado] == [4500]


async def test_centro_repetido_es_rechazado(client, session):
    payload = {"nombre": "Pastas", "tarifa_hora": 1, "horas_turno": 6, "habilitado": True}
    await client.post("/costos/centros-trabajo", json=payload)
    response = await client.post("/costos/centros-trabajo", json=payload)
    assert response.status_code == 422


# ── 7.9 · el endpoint de costeo ─────────────────────────────────────────────

async def test_el_endpoint_devuelve_las_tres_capas(client, session):
    await _make_centro(session)
    harina = await _make_insumo(session, precio=780)
    masa = await _make_producto(session, codigo="CE", nombre="Masa", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    await _make_proceso(session, "ELAB-CE", "ELABORACION", 100, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=100, unidad="KG", orden=1),
    ])

    response = await client.get(f"/costos/costeo-grafo/{masa.id}")

    assert response.status_code == 200
    cuerpo = response.json()
    assert cuerpo["costo_insumos"] == 78000.0
    assert "costo_mano_obra" in cuerpo and "costo_cif" in cuerpo
    assert cuerpo["costo_unitario"] == 780.0


async def test_un_articulo_sin_proceso_lo_dice(client, session):
    huerfano = await _make_producto(session, codigo="CH", nombre="Huérfano")

    response = await client.get(f"/costos/costeo-grafo/{huerfano.id}")

    assert response.status_code == 200
    assert any("no es salida" in p for p in response.json()["pendientes"])


# ── 7.9 y 7.10 · el reporte de materia prima sobre el costo por capas ──────

async def test_costos_materia_prima_usa_las_capas_con_el_flag(client, session, monkeypatch):
    from app.config import get_settings as _settings

    await _make_centro(session)
    harina = await _make_insumo(session, precio=780)
    masa = await _make_producto(session, codigo="CF", nombre="Masa", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False,
                                lote_produccion=100, tiempo_produccion=40)
    await _make_proceso(session, "ELAB-CF", "ELABORACION", 100, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=100, unidad="KG", orden=1),
    ])

    sin_flag = await client.get(f"/costos/costos_materia_prima/{masa.id}")
    assert sin_flag.json()["costeo_por_capas"] is False

    monkeypatch.setenv("MOTOR_GRAFO", "true")
    _settings.cache_clear()
    try:
        con_flag = await client.get(f"/costos/costos_materia_prima/{masa.id}")
    finally:
        _settings.cache_clear()

    cuerpo = con_flag.json()
    assert cuerpo["costeo_por_capas"] is True
    assert cuerpo["costo_unitario_mp"] == 780.0
    # El costo de máquina desapareció: el costo de fábrica es el CIF.
    assert "costo_unitario_maquina" not in cuerpo
    assert "costo_unitario_fab" in cuerpo and "tasa_cif_hora" in cuerpo


# ── separar-precio-insumo-del-stock · precio unitario ──────────────────────

async def test_el_grafo_divide_por_la_presentacion(session):
    await _make_centro(session)
    harina = await _make_insumo(session, nombre="Harina", unidad_medida="GR", cantidad=18000,
                                precio=45000, presentacion_cantidad=25000)
    masa = await _make_producto(session, codigo="PU1", nombre="Masa PU", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    await _make_proceso(session, "ELAB-PU1", "ELABORACION", 6, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=6000, unidad="GR", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=6, unidad="KG", orden=1),
    ])

    costo = await costeo_grafo_service.costo_de_articulo(session, masa.id)

    # 6000 g × 45000 / 25000 = 10800, no 6000 × 45000.
    assert round(costo.costo_insumos, 2) == 10800.0
    # Sin pendientes de insumos; los costos de fábrica no se cargan acá.
    assert costo.pendientes == ["Costos de fábrica sin configurar"]


async def test_el_grafo_no_depende_del_stock(session):
    await _make_centro(session)
    harina = await _make_insumo(session, precio=780)
    masa = await _make_producto(session, codigo="PU2", nombre="Masa PU2", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    await _make_proceso(session, "ELAB-PU2", "ELABORACION", 100, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=100, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=100, unidad="KG", orden=1),
    ])
    antes = (await costeo_grafo_service.costo_de_articulo(session, masa.id)).costo_insumos

    harina.cantidad = 7
    await session.commit()
    despues = (await costeo_grafo_service.costo_de_articulo(session, masa.id)).costo_insumos

    assert despues == antes == 78000


async def test_el_grafo_marca_pendiente_el_insumo_sin_presentacion(session):
    await _make_centro(session)
    sal = await _make_insumo(session, nombre="Sal sin presentacion", precio=500, presentacion_cantidad=None)
    masa = await _make_producto(session, codigo="PU3", nombre="Masa PU3", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    await _make_proceso(session, "ELAB-PU3", "ELABORACION", 10, [
        dict(rol="ENTRADA", insumo_id=sal.id, cantidad=2, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=10, unidad="KG", orden=1),
    ])

    costo = await costeo_grafo_service.costo_de_articulo(session, masa.id)

    assert costo.costo_insumos == 0
    assert any("Sal sin presentacion" in p for p in costo.pendientes)


async def test_los_dos_motores_dan_el_mismo_costo_de_materia_prima(client, session, monkeypatch):
    from app.config import get_settings as _settings
    from app.models.productos import Costos

    await _make_centro(session)
    harina = await _make_insumo(session, nombre="Harina", unidad_medida="GR", cantidad=18000,
                                precio=45000, presentacion_cantidad=25000)
    masa = await _make_producto(session, codigo="PU4", nombre="Masa PU4", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False,
                                lote_produccion=100, tiempo_produccion=40)
    # Misma receta en los dos motores: 6000 g de harina para un lote de 100 kg.
    session.add(Costos(producto_id=masa.id, insumo_id=harina.id, cantidad=6000))
    await session.commit()
    await _make_proceso(session, "ELAB-PU4", "ELABORACION", 100, [
        dict(rol="ENTRADA", insumo_id=harina.id, cantidad=6000, unidad="GR", orden=0),
        dict(rol="SALIDA", producto_id=masa.id, cantidad=100, unidad="KG", orden=1),
    ])

    clasico = (await client.get(f"/costos/costos_materia_prima/{masa.id}")).json()
    monkeypatch.setenv("MOTOR_GRAFO", "true")
    _settings.cache_clear()
    try:
        grafo = (await client.get(f"/costos/costos_materia_prima/{masa.id}")).json()
    finally:
        _settings.cache_clear()

    assert clasico["costeo_por_capas"] is False
    assert grafo["costeo_por_capas"] is True
    # 10800 / 100 kg = 108 por kilo, en los dos.
    assert clasico["costo_unitario_mp"] == grafo["costo_unitario_mp"] == 108.0


# ── Lote en unidades contra máquinas en kilos (medialunas) ──────────────────

async def test_un_lote_en_unidades_ocupa_la_maquina_por_su_peso(session):
    from app.models.maquinaria import Maquina, ProcesoOperacion

    await _make_centro(session, tarifa=6000)
    masa = await _make_producto(session, codigo="MM", nombre="Masa", is_producto=False,
                                naturaleza="SEMIELABORADO", unidad_base="KG", vendible=False)
    crudas = await _make_producto(session, codigo="MC", nombre="Medialunas Crudas")
    cocidas = await _make_producto(session, codigo="MD", nombre="Medialunas", peso_unitario_g=80)
    elaboracion = await _make_proceso(session, "ELAB-MC", "TRANSFORMACION", 250, [
        dict(rol="ENTRADA", producto_id=masa.id, cantidad=20, unidad="KG", orden=0),
        dict(rol="SALIDA", producto_id=crudas.id, cantidad=250, unidad="UN", gramaje_g=80, orden=1),
    ], unidad="UN")
    coccion = await _make_proceso(session, "COC-MC", "TRANSFORMACION", 250, [
        dict(rol="ENTRADA", producto_id=crudas.id, cantidad=250, unidad="UN", orden=0),
        # Sin gramaje en la línea: vale el peso unitario del producto.
        dict(rol="SALIDA", producto_id=cocidas.id, cantidad=250, unidad="UN", orden=1),
    ], unidad="UN")
    session.add(Maquina(codigo="SO", nombre="Sobadora", tipo="SOBADORA", capacidad=2, capacidad_unidad="KG",
                        minutos_setup=0, minutos_limpieza=0, tarifa_hora=0, area="Todos", estado="ACTIVA"))
    for proceso in (elaboracion, coccion):
        session.add(ProcesoOperacion(proceso_id=proceso.id, nombre="Sobado", maquina_tipo="SOBADORA",
                                     minutos_por_bacha=3, minutos_por_unidad=0, requiere_operario=True, orden=0))
    await session.commit()

    # 250 × 80 g = 20 kg: 10 pasadas de 2 kg, no 125.
    costo = await costeo_grafo_service.costo_de_articulo(session, crudas.id)
    assert costo.minutos_mano_obra == 30
    assert costo.cantidad_buena == 250
    assert costo.costo_mano_obra / costo.cantidad_buena == 12
    assert (await costeo_grafo_service.costo_de_articulo(session, cocidas.id)).minutos_mano_obra == 30
