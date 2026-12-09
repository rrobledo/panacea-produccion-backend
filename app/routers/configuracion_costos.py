"""Configuración de costos: mano de obra (mano-obra-configurable D5), costos
indirectos de fábrica y bienes (cif-y-depreciacion D5)."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_session
from app.models.cif import Bien, CifItem
from app.models.item_gasto import ItemGasto
from app.models.mano_obra import Personal
from app.models.maquinaria import Maquina
from app.models.productos import Productos
from app.schemas.cif import (
    BienRead,
    BienWrite,
    CifItemRead,
    CifItemWrite,
    CifMesRead,
    CifMesWrite,
    OverrideRead,
    OverrideWrite,
    ParametrosMesRead,
    ParametrosMesWrite,
)
from app.schemas.mano_obra import ManoObraMesRead, ManoObraMesWrite, PersonalRead, PersonalWrite
from app.services import cierre_service, cif_service, mano_obra_service, precio_sugerido_service

router = APIRouter(prefix="/configuracion", tags=["configuracion-costos"])


@router.get("/mano-obra", response_model=ManoObraMesRead)
async def get_mano_obra(periodo: str | None = None, session: AsyncSession = Depends(get_session)):
    mes = await mano_obra_service.resolver(session, mano_obra_service.parse_periodo(periodo))
    return ManoObraMesRead.from_mes(mes)


@router.put("/mano-obra", response_model=ManoObraMesRead)
async def put_mano_obra(
    payload: ManoObraMesWrite, periodo: str | None = None, session: AsyncSession = Depends(get_session)
):
    fecha = mano_obra_service.parse_periodo(periodo)
    await cierre_service.exigir_abierto(session, fecha)
    await mano_obra_service.guardar(
        session,
        fecha,
        payload.sueldo_bruto_promedio,
        payload.pct_cargas,
        payload.pct_sac,
        payload.pct_vacaciones,
        [(h.personal_id, h.horas) for h in payload.horas],
    )
    return ManoObraMesRead.from_mes(await mano_obra_service.resolver(session, fecha))


@router.post("/mano-obra/personal", response_model=PersonalRead, status_code=status.HTTP_201_CREATED)
async def create_personal(payload: PersonalWrite, session: AsyncSession = Depends(get_session)):
    persona = Personal(nombre=payload.nombre.strip(), activo=payload.activo)
    session.add(persona)
    await session.commit()
    await session.refresh(persona)
    return persona


@router.put("/mano-obra/personal/{personal_id}", response_model=PersonalRead)
async def update_personal(
    personal_id: int, payload: PersonalWrite, session: AsyncSession = Depends(get_session)
):
    """No hay borrado: se desactiva, para no perder las horas de meses anteriores."""
    persona = await session.get(Personal, personal_id)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Personal no encontrado")
    persona.nombre = payload.nombre.strip()
    persona.activo = payload.activo
    await session.commit()
    await session.refresh(persona)
    return persona


# ── Costos indirectos de fábrica (cif-y-depreciacion D5) ───────────────────


async def _validar_item_gasto(session: AsyncSession, item_gasto_id: int | None) -> None:
    if item_gasto_id is not None and await session.get(ItemGasto, item_gasto_id) is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No existe el ítem de gasto")


@router.get("/cif", response_model=CifMesRead)
async def get_cif(periodo: str | None = None, session: AsyncSession = Depends(get_session)):
    fecha = mano_obra_service.parse_periodo(periodo)
    return CifMesRead.from_mes(await cif_service.resolver(session, fecha, con_sugerencias=True))


@router.put("/cif", response_model=CifMesRead)
async def put_cif(payload: CifMesWrite, periodo: str | None = None, session: AsyncSession = Depends(get_session)):
    fecha = mano_obra_service.parse_periodo(periodo)
    await cierre_service.exigir_abierto(session, fecha)
    await cif_service.guardar(
        session, fecha, [(i.cif_item_id, i.importe) for i in payload.importes], payload.horas_normales_mes
    )
    return CifMesRead.from_mes(await cif_service.resolver(session, fecha, con_sugerencias=True))


@router.post("/cif/items", response_model=CifItemRead, status_code=status.HTTP_201_CREATED)
async def create_cif_item(payload: CifItemWrite, session: AsyncSession = Depends(get_session)):
    await _validar_item_gasto(session, payload.item_gasto_id)
    item = CifItem(**payload.model_dump())
    item.nombre = item.nombre.strip()
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return item


@router.put("/cif/items/{item_id}", response_model=CifItemRead)
async def update_cif_item(item_id: int, payload: CifItemWrite, session: AsyncSession = Depends(get_session)):
    """Sin borrado: un ítem se desactiva para no perder sus importes."""
    item = await session.get(CifItem, item_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ítem de CIF no encontrado")
    await _validar_item_gasto(session, payload.item_gasto_id)
    for campo, valor in payload.model_dump().items():
        setattr(item, campo, valor)
    item.nombre = item.nombre.strip()
    await session.commit()
    await session.refresh(item)
    return item


# ── Bienes y depreciación ──────────────────────────────────────────────────


def _leer_bien(bien: Bien, periodo) -> BienRead:
    leido = BienRead.model_validate(bien)
    leido.depreciacion_mensual = round(cif_service.depreciacion_mensual(bien), 2)
    leido.depreciacion_mes = round(cif_service.depreciacion_en(bien, periodo), 2)
    leido.meses_restantes = cif_service.meses_restantes(bien, periodo)
    return leido


async def _guardar_bien(session: AsyncSession, bien: Bien, payload: BienWrite) -> None:
    if payload.maquina_id is not None:
        if await session.get(Maquina, payload.maquina_id) is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No existe la máquina")
        otro = (
            await session.execute(
                select(Bien).where(Bien.maquina_id == payload.maquina_id, Bien.id != (bien.id or 0))
            )
        ).scalars().first()
        if otro is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"La máquina ya está vinculada al bien '{otro.nombre}'",
            )
    for campo, valor in payload.model_dump().items():
        setattr(bien, campo, valor)
    bien.nombre = bien.nombre.strip()
    session.add(bien)
    await session.commit()
    await session.refresh(bien)


@router.get("/bienes", response_model=list[BienRead])
async def list_bienes(periodo: str | None = None, session: AsyncSession = Depends(get_session)):
    fecha = mano_obra_service.parse_periodo(periodo)
    bienes = (await session.execute(select(Bien).order_by(Bien.nombre, Bien.id))).scalars().all()
    return [_leer_bien(b, fecha) for b in bienes]


@router.post("/bienes", response_model=BienRead, status_code=status.HTTP_201_CREATED)
async def create_bien(payload: BienWrite, session: AsyncSession = Depends(get_session)):
    bien = Bien()
    await _guardar_bien(session, bien, payload)
    return _leer_bien(bien, mano_obra_service.periodo_actual())


@router.put("/bienes/{bien_id}", response_model=BienRead)
async def update_bien(bien_id: int, payload: BienWrite, session: AsyncSession = Depends(get_session)):
    """Sin borrado: un bien se da de baja con `fecha_baja`."""
    bien = await session.get(Bien, bien_id)
    if bien is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bien no encontrado")
    await _guardar_bien(session, bien, payload)
    return _leer_bien(bien, mano_obra_service.periodo_actual())


# ── Parámetros y porcentajes (costo-fabrica-y-precios-sugeridos D5) ────────


async def _parametros_read(session: AsyncSession, periodo) -> ParametrosMesRead:
    mes = await precio_sugerido_service.parametros(session, periodo)
    nombres = dict(
        (await session.execute(select(Productos.id, Productos.nombre).where(Productos.id.in_(mes.por_producto)))).all()
    ) if mes.por_producto else {}
    overrides = [
        OverrideRead(categoria=c, pct_fabrica=o.pct_fabrica, pct_locales=o.pct_locales)
        for c, o in sorted(mes.por_categoria.items())
    ] + [
        OverrideRead(producto_id=pid, producto_nombre=nombres.get(pid), pct_fabrica=o.pct_fabrica, pct_locales=o.pct_locales)
        for pid, o in sorted(mes.por_producto.items(), key=lambda x: nombres.get(x[0]) or "")
    ]
    return ParametrosMesRead(
        periodo=mes.periodo,
        pct_fabrica=mes.pct_fabrica,
        pct_locales=mes.pct_locales,
        pct_merma_general=mes.pct_merma_general,
        pct_iva=mes.pct_iva,
        redondeo_precio=mes.redondeo_precio,
        copiados=mes.copiados,
        configurado=mes.configurado,
        overrides=overrides,
    )


@router.get("/parametros", response_model=ParametrosMesRead)
async def get_parametros(periodo: str | None = None, session: AsyncSession = Depends(get_session)):
    return await _parametros_read(session, mano_obra_service.parse_periodo(periodo))


@router.put("/parametros", response_model=ParametrosMesRead)
async def put_parametros(
    payload: ParametrosMesWrite, periodo: str | None = None, session: AsyncSession = Depends(get_session)
):
    fecha = mano_obra_service.parse_periodo(periodo)
    await cierre_service.exigir_abierto(session, fecha)
    await precio_sugerido_service.guardar(session, fecha, payload.model_dump())
    return await _parametros_read(session, fecha)


@router.put("/parametros/overrides", response_model=ParametrosMesRead)
async def put_overrides(
    payload: list[OverrideWrite], periodo: str | None = None, session: AsyncSession = Depends(get_session)
):
    """Reemplaza la lista completa de excepciones (no tienen período)."""
    await precio_sugerido_service.reemplazar_overrides(session, [o.model_dump() for o in payload])
    return await _parametros_read(session, mano_obra_service.parse_periodo(periodo))
