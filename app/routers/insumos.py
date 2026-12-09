from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import usuario_opcional
from app.deps import get_session
from app.models.insumos import Insumos
from app.models.user import User
from app.schemas.insumos import (
    AprobarPrecio,
    InsumoCreate,
    InsumoPrecioRead,
    InsumoRead,
    InsumoUpdate,
    PrecioPropuestoRead,
)
from app.schemas.stock import StockMovimientoRead
from app.services import insumo_precio_service, stock_service

router = APIRouter(prefix="/insumos", tags=["insumos"])


async def _get_insumo_or_404(session: AsyncSession, insumo_id: int) -> Insumos:
    insumo = await session.get(Insumos, insumo_id)
    if insumo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Insumo not found")
    return insumo


@router.get("", response_model=list[InsumoRead])
async def list_insumos(
    nombre: str | None = None,
    q: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    busqueda = nombre or q
    stmt = select(Insumos).order_by(Insumos.nombre)
    if busqueda:
        stmt = stmt.where(Insumos.nombre.ilike(f"%{busqueda}%"))
    result = await session.execute(stmt)
    insumos = result.scalars().all()
    comprometido_map = await stock_service.get_comprometido_map(session, [i.id for i in insumos])
    con_propuesta = await insumo_precio_service.insumos_con_propuesta(session)
    return [
        InsumoRead.from_orm_row(i, comprometido_map.get(i.id, 0), i.id in con_propuesta) for i in insumos
    ]


# Rutas fijas antes de /{insumo_id} (historico-precios-insumos, D8).

@router.get("/precios-propuestos", response_model=list[PrecioPropuestoRead])
async def list_precios_propuestos(session: AsyncSession = Depends(get_session)):
    return await insumo_precio_service.propuestas_pendientes(session)


async def _precio_read(session: AsyncSession, insumo_id: int, precio_id: int) -> dict:
    return next(f for f in await insumo_precio_service.historial(session, insumo_id) if f["id"] == precio_id)


@router.post("/precios/{precio_id}/aprobar", response_model=InsumoPrecioRead)
async def aprobar_precio(
    precio_id: int,
    payload: AprobarPrecio | None = None,
    session: AsyncSession = Depends(get_session),
    usuario: User | None = Depends(usuario_opcional),
):
    correcciones = payload.model_dump() if payload else {}
    fila = await insumo_precio_service.aprobar(
        session, precio_id, usuario.id if usuario else None, **correcciones
    )
    insumo_id = fila.insumo_id
    await session.commit()
    return await _precio_read(session, insumo_id, precio_id)


@router.post("/precios/{precio_id}/rechazar", response_model=InsumoPrecioRead)
async def rechazar_precio(
    precio_id: int,
    session: AsyncSession = Depends(get_session),
    usuario: User | None = Depends(usuario_opcional),
):
    fila = await insumo_precio_service.rechazar(session, precio_id, usuario.id if usuario else None)
    insumo_id = fila.insumo_id
    await session.commit()
    return await _precio_read(session, insumo_id, precio_id)


@router.post("", response_model=InsumoRead, status_code=status.HTTP_201_CREATED)
async def create_insumo(
    payload: InsumoCreate,
    session: AsyncSession = Depends(get_session),
    usuario: User | None = Depends(usuario_opcional),
):
    datos = payload.model_dump()
    if datos["presentacion_cantidad"] is None and payload.cantidad > 0:
        datos["presentacion_cantidad"] = payload.cantidad
    insumo = Insumos(**datos)
    session.add(insumo)
    await session.flush()
    if insumo.cantidad:
        # La cantidad de apertura ya viene seteada arriba (Insumos(**payload));
        # esto solo deja el rastro en el ledger, sin volver a sumar el delta.
        stock_service.registrar_apertura(session, insumo, insumo.cantidad)
    insumo_precio_service.registrar_manual(session, insumo, usuario.id if usuario else None)
    await session.commit()
    await session.refresh(insumo)
    return InsumoRead.from_orm_row(insumo)


@router.get("/{insumo_id}", response_model=InsumoRead)
async def get_insumo(insumo_id: int, session: AsyncSession = Depends(get_session)):
    insumo = await _get_insumo_or_404(session, insumo_id)
    comprometido_map = await stock_service.get_comprometido_map(session, [insumo_id])
    return InsumoRead.from_orm_row(insumo, comprometido_map.get(insumo_id, 0))


@router.put("/{insumo_id}", response_model=InsumoRead)
async def update_insumo(
    insumo_id: int,
    payload: InsumoUpdate,
    session: AsyncSession = Depends(get_session),
    usuario: User | None = Depends(usuario_opcional),
):
    insumo = await _get_insumo_or_404(session, insumo_id)
    antes = (insumo.precio, insumo.presentacion_cantidad)
    for field, value in payload.model_dump(exclude_none=True).items():
        setattr(insumo, field, value)
    if (insumo.precio, insumo.presentacion_cantidad) != antes:
        # Cambio manual de precio o presentación: queda en el historial (D3).
        insumo_precio_service.registrar_manual(session, insumo, usuario.id if usuario else None)
    await session.commit()
    await session.refresh(insumo)
    comprometido_map = await stock_service.get_comprometido_map(session, [insumo_id])
    return InsumoRead.from_orm_row(insumo, comprometido_map.get(insumo_id, 0))


@router.delete("/{insumo_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_insumo(insumo_id: int, session: AsyncSession = Depends(get_session)):
    insumo = await _get_insumo_or_404(session, insumo_id)
    await session.delete(insumo)
    await session.commit()


@router.get("/{insumo_id}/precios", response_model=list[InsumoPrecioRead])
async def list_precios(insumo_id: int, session: AsyncSession = Depends(get_session)):
    await _get_insumo_or_404(session, insumo_id)
    return await insumo_precio_service.historial(session, insumo_id)


@router.get("/{insumo_id}/movimientos", response_model=list[StockMovimientoRead])
async def list_movimientos(insumo_id: int, session: AsyncSession = Depends(get_session)):
    await _get_insumo_or_404(session, insumo_id)
    return await stock_service.list_movimientos(session, insumo_id)
