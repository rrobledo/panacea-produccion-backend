"""historico-precios-insumos: API de historial y propuestas de precio."""

from datetime import date, timedelta

HOY = date.today()


async def _insumo(client, headers=None, **overrides):
    payload = {"nombre": "Harina", "unidad_medida": "GR", "cantidad": 0, "presentacion_cantidad": 25000, "precio": 45000}
    payload.update(overrides)
    response = await client.post("/costos/insumos", json=payload, headers=headers or {})
    assert response.status_code == 201
    return response.json()


async def _compra(client, insumo_id, precio_unitario=48000, cantidad=2, fecha=HOY, numero="0001-1"):
    proveedores = (await client.get("/costos/proveedores")).json()
    proveedor = next((p for p in proveedores if p["cuit"] == "30-99"), None)
    if proveedor is None:
        proveedor = (await client.post("/costos/proveedores", json={"nombre": "Molino SA", "cuit": "30-99"})).json()
    response = await client.post(
        "/costos/compras",
        json={
            "proveedor_id": proveedor["id"], "tipo_comprobante": "FACTURA_A", "numero": numero,
            "fecha": fecha.isoformat(), "condicion_pago": "CUENTA_CORRIENTE",
            "detalle": [{"tipo": "INSUMO", "insumo_id": insumo_id, "descripcion": "Harina",
                         "cantidad": cantidad, "precio_unitario": precio_unitario, "alicuota_iva": 21}],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _historial(client, insumo_id):
    response = await client.get(f"/costos/insumos/{insumo_id}/precios")
    assert response.status_code == 200
    return response.json()


# ── 3.1 / 3.2 · usuario opcional y cambios manuales ─────────────────────────

async def test_el_alta_registra_el_precio_con_el_usuario_del_token(client, auth_header):
    headers = await auth_header("user", email="ana@example.com")
    insumo = await _insumo(client, headers=headers)

    [fila] = await _historial(client, insumo["id"])
    assert fila["precio"] == 45000 and fila["presentacion_cantidad"] == 25000 and fila["precio_unitario"] == 1.8
    assert fila["origen"] == "MANUAL" and fila["estado"] == "APROBADO"
    assert fila["vigente_desde"] == HOY.isoformat() and fila["usuario"] == "ana@example.com"


async def test_sin_token_o_con_token_invalido_no_da_401(client):
    sin_token = await _insumo(client, nombre="Sin token")
    invalido = await _insumo(client, headers={"Authorization": "Bearer basura"}, nombre="Token invalido")

    assert (await _historial(client, sin_token["id"]))[0]["usuario"] is None
    assert (await _historial(client, invalido["id"]))[0]["usuario"] is None


async def test_cambiar_el_precio_agrega_una_fila_y_conserva_la_anterior(client):
    insumo = await _insumo(client)
    response = await client.put(
        f"/costos/insumos/{insumo['id']}", json={"nombre": "Harina", "unidad_medida": "GR", "precio": 48000}
    )
    assert response.status_code == 200

    precios = [f["precio"] for f in await _historial(client, insumo["id"])]
    assert precios == [48000, 45000]


async def test_cambiar_solo_el_stock_no_agrega_nada(client):
    insumo = await _insumo(client)
    await client.put(
        f"/costos/insumos/{insumo['id']}",
        json={"nombre": "Harina", "unidad_medida": "GR", "precio": 45000, "cantidad": 300},
    )

    assert len(await _historial(client, insumo["id"])) == 1


# ── 3.3 · compras ───────────────────────────────────────────────────────────

async def test_la_compra_propone_sin_cambiar_el_precio(client):
    insumo = await _insumo(client)
    compra = await _compra(client, insumo["id"])

    propuesta = (await _historial(client, insumo["id"]))[0]
    assert propuesta["estado"] == "PROPUESTO" and propuesta["origen"] == "COMPRA"
    # Sin IVA: 2 × 48000 neto, aunque la línea lleva 21 %.
    assert propuesta["precio"] == 48000
    assert propuesta["compra_id"] == compra["id"] and propuesta["proveedor"] == "Molino SA"
    assert (await client.get(f"/costos/insumos/{insumo['id']}")).json()["precio"] == 45000


async def test_borrar_la_compra_borra_la_pendiente_y_conserva_la_aprobada(client):
    insumo = await _insumo(client)
    aprobada = await _compra(client, insumo["id"], precio_unitario=48000, fecha=HOY - timedelta(days=2), numero="A")
    fila = next(f for f in await _historial(client, insumo["id"]) if f["estado"] == "PROPUESTO")
    assert (await client.post(f"/costos/insumos/precios/{fila['id']}/aprobar")).status_code == 200
    pendiente = await _compra(client, insumo["id"], precio_unitario=50000, numero="B")

    assert (await client.delete(f"/costos/compras/{pendiente['id']}")).status_code == 204
    assert (await client.delete(f"/costos/compras/{aprobada['id']}")).status_code == 204

    historial = await _historial(client, insumo["id"])
    # La manual del alta (hoy) y la aprobada de la compra (hace 2 días), sin vínculo.
    assert [(f["precio"], f["estado"], f["compra_id"]) for f in historial] == [
        (45000, "APROBADO", None),
        (48000, "APROBADO", None),
    ]


# ── 3.4 · listados, aprobar y rechazar ──────────────────────────────────────

async def test_precios_propuestos_con_variacion(client):
    insumo = await _insumo(client)
    await _compra(client, insumo["id"], precio_unitario=49500)

    response = await client.get("/costos/insumos/precios-propuestos")
    assert response.status_code == 200
    [propuesta] = response.json()
    assert propuesta["insumo_nombre"] == "Harina" and propuesta["compra_numero"] == "0001-1"
    assert propuesta["precio_unitario_actual"] == 1.8 and propuesta["precio_unitario"] == 1.98
    assert propuesta["variacion_pct"] == 10.0


async def test_el_listado_marca_los_insumos_con_propuesta(client):
    con = await _insumo(client, nombre="Con propuesta")
    await _insumo(client, nombre="Sin propuesta")
    await _compra(client, con["id"])

    marcas = {i["nombre"]: i["precio_propuesto_pendiente"] for i in (await client.get("/costos/insumos")).json()}
    assert marcas == {"Con propuesta": True, "Sin propuesta": False}


async def test_aprobar_con_correccion_y_usuario(client, auth_header):
    headers = await auth_header("user", email="beto@example.com")
    insumo = await _insumo(client)
    await _compra(client, insumo["id"])
    propuesta = (await _historial(client, insumo["id"]))[0]

    response = await client.post(
        f"/costos/insumos/precios/{propuesta['id']}/aprobar",
        json={"presentacion_cantidad": 50000}, headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["estado"] == "APROBADO" and body["usuario"] == "beto@example.com"
    actual = (await client.get(f"/costos/insumos/{insumo['id']}")).json()
    assert actual["precio"] == 48000 and actual["presentacion_cantidad"] == 50000 and actual["precio_unitario"] == 0.96
    assert actual["precio_propuesto_pendiente"] is False


async def test_rechazar_y_conflicto_al_repetir(client):
    insumo = await _insumo(client)
    await _compra(client, insumo["id"])
    propuesta = (await _historial(client, insumo["id"]))[0]

    assert (await client.post(f"/costos/insumos/precios/{propuesta['id']}/rechazar")).json()["estado"] == "RECHAZADO"
    assert (await client.post(f"/costos/insumos/precios/{propuesta['id']}/aprobar")).status_code == 409
    assert (await client.get(f"/costos/insumos/{insumo['id']}")).json()["precio"] == 45000


async def test_aprobar_con_fecha_futura_da_400(client):
    insumo = await _insumo(client)
    await _compra(client, insumo["id"])
    propuesta = (await _historial(client, insumo["id"]))[0]

    response = await client.post(
        f"/costos/insumos/precios/{propuesta['id']}/aprobar",
        json={"vigente_desde": (HOY + timedelta(days=1)).isoformat()},
    )
    assert response.status_code == 400


async def test_aprobar_un_precio_inexistente_da_404(client):
    assert (await client.post("/costos/insumos/precios/999999/aprobar")).status_code == 404
