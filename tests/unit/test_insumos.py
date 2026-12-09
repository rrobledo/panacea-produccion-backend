async def test_list_insumos_filters_by_name(client):
    await client.post("/costos/insumos", json={"nombre": "Harina 000", "unidad_medida": "KG", "cantidad": 1, "precio": 1000})
    await client.post("/costos/insumos", json={"nombre": "Azucar", "unidad_medida": "KG", "cantidad": 1, "precio": 800})

    response = await client.get("/costos/insumos", params={"nombre": "harina"})
    assert response.status_code == 200
    nombres = [i["nombre"] for i in response.json()]
    assert nombres == ["Harina 000"]


async def test_list_insumos_q_alias_filters_like_nombre(client):
    await client.post("/costos/insumos", json={"nombre": "Harina 000", "unidad_medida": "KG", "cantidad": 1, "precio": 1000})
    await client.post("/costos/insumos", json={"nombre": "Azucar", "unidad_medida": "KG", "cantidad": 1, "precio": 800})

    response = await client.get("/costos/insumos", params={"q": "harina"})
    assert response.status_code == 200
    nombres = [i["nombre"] for i in response.json()]
    assert nombres == ["Harina 000"]


async def test_create_insumo_returns_201_with_generated_id(client):
    response = await client.post(
        "/costos/insumos", json={"nombre": "Levadura", "unidad_medida": "GR", "cantidad": 500, "precio": 200}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["nombre"] == "Levadura"
    assert isinstance(body["id"], int)


def test_precio_unitario_divide_el_precio_por_la_presentacion():
    from app.models.insumos import Insumos

    insumo = Insumos(nombre="Harina", unidad_medida="GR", cantidad=18000, precio=45000, presentacion_cantidad=25000)
    assert insumo.precio_unitario == 1.8


def test_precio_unitario_es_none_sin_presentacion():
    from app.models.insumos import Insumos

    insumo = Insumos(nombre="Sal", unidad_medida="GR", cantidad=0, precio=500, presentacion_cantidad=None)
    assert insumo.precio_unitario is None


async def test_create_insumo_con_presentacion_devuelve_precio_unitario(client):
    response = await client.post(
        "/costos/insumos",
        json={"nombre": "Harina", "unidad_medida": "GR", "cantidad": 18000, "presentacion_cantidad": 25000, "precio": 45000},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["presentacion_cantidad"] == 25000
    assert body["precio_unitario"] == 1.8
    assert body["cantidad"] == 18000


async def test_create_insumo_sin_presentacion_usa_la_cantidad(client):
    # Cliente viejo (panacea-compras): para él, cantidad es la presentación.
    response = await client.post(
        "/costos/insumos", json={"nombre": "Azucar", "unidad_medida": "GR", "cantidad": 1000, "precio": 1200}
    )
    assert response.status_code == 201
    assert response.json()["presentacion_cantidad"] == 1000
    assert response.json()["precio_unitario"] == 1.2


async def test_create_insumo_sin_presentacion_ni_cantidad_queda_sin_presentacion(client):
    response = await client.post(
        "/costos/insumos", json={"nombre": "Sal", "unidad_medida": "GR", "cantidad": 0, "precio": 500}
    )
    assert response.status_code == 201
    assert response.json()["presentacion_cantidad"] is None
    assert response.json()["precio_unitario"] is None


async def test_create_insumo_rechaza_presentacion_no_positiva(client):
    for presentacion in (0, -5):
        response = await client.post(
            "/costos/insumos",
            json={"nombre": "Sal", "unidad_medida": "GR", "cantidad": 10, "presentacion_cantidad": presentacion, "precio": 500},
        )
        assert response.status_code in (400, 422)


async def test_update_insumo_cambia_la_presentacion(client):
    insumo = (await client.post(
        "/costos/insumos",
        json={"nombre": "Harina", "unidad_medida": "GR", "cantidad": 18000, "presentacion_cantidad": 25000, "precio": 45000},
    )).json()

    response = await client.put(
        f"/costos/insumos/{insumo['id']}",
        json={"nombre": "Harina", "unidad_medida": "GR", "precio": 45000, "presentacion_cantidad": 50000},
    )
    assert response.status_code == 200
    assert response.json()["presentacion_cantidad"] == 50000
    assert response.json()["precio_unitario"] == 0.9


async def test_update_insumo_sin_presentacion_la_conserva(client):
    insumo = (await client.post(
        "/costos/insumos",
        json={"nombre": "Harina", "unidad_medida": "GR", "cantidad": 18000, "presentacion_cantidad": 25000, "precio": 45000},
    )).json()

    response = await client.put(
        f"/costos/insumos/{insumo['id']}", json={"nombre": "Harina", "unidad_medida": "GR", "precio": 50000}
    )
    assert response.status_code == 200
    assert response.json()["presentacion_cantidad"] == 25000
    assert response.json()["precio_unitario"] == 2.0


async def test_cambiar_el_stock_no_cambia_el_precio_unitario(client):
    insumo = (await client.post(
        "/costos/insumos",
        json={"nombre": "Harina", "unidad_medida": "GR", "cantidad": 18000, "presentacion_cantidad": 25000, "precio": 45000},
    )).json()

    response = await client.put(
        f"/costos/insumos/{insumo['id']}",
        json={"nombre": "Harina", "unidad_medida": "GR", "precio": 45000, "cantidad": 3},
    )
    assert response.json()["cantidad"] == 3
    assert response.json()["precio_unitario"] == 1.8
