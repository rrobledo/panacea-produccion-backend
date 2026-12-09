"""Historial de precios de insumos (historico-precios-insumos).

- El precio vigente de un insumo en una fecha es el último APROBADO con
  vigente_desde <= fecha; con la misma fecha gana el de mayor id (D2).
- `costos_insumos.precio` y `presentacion_cantidad` son una copia del vigente
  hoy: el costeo los sigue leyendo de ahí (D1).
- Las compras nunca cambian un precio: proponen una fila que alguien aprueba o
  rechaza (D5, D7).

Ver openspec/changes/historico-precios-insumos/design.md en `panacea-produccion`.
"""

from datetime import date, datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.compra import Compra, CompraDetalle
from app.models.insumo_precio import (
    ESTADO_APROBADO,
    ESTADO_PROPUESTO,
    ESTADO_RECHAZADO,
    ORIGEN_COMPRA,
    ORIGEN_MANUAL,
    InsumoPrecio,
)
from app.models.insumos import Insumos
from app.models.proveedor import Proveedor
from app.models.user import User

# Diferencias menores no son un precio nuevo (redondeos de la factura).
TOLERANCIA_PRECIO = 0.01


def hoy() -> date:
    """Fecha de hoy del servidor; función aparte para poder fijarla en tests."""
    return date.today()


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


async def precio_vigente(session: AsyncSession, insumo_id: int, fecha: date) -> InsumoPrecio | None:
    return (
        await session.execute(
            select(InsumoPrecio)
            .where(
                InsumoPrecio.insumo_id == insumo_id,
                InsumoPrecio.estado == ESTADO_APROBADO,
                InsumoPrecio.vigente_desde <= fecha,
            )
            .order_by(InsumoPrecio.vigente_desde.desc(), InsumoPrecio.id.desc())
            .limit(1)
        )
    ).scalars().first()


async def sincronizar_vigente(session: AsyncSession, insumo: Insumos) -> None:
    """Copia al insumo el precio vigente hoy. Sin historial, lo deja como está."""
    await session.flush()
    vigente = await precio_vigente(session, insumo.id, hoy())
    if vigente is not None:
        insumo.precio = vigente.precio
        insumo.presentacion_cantidad = vigente.presentacion_cantidad


def registrar_manual(session: AsyncSession, insumo: Insumos, usuario_id: int | None) -> InsumoPrecio:
    """Registra el precio y la presentación actuales del insumo como aprobados hoy.

    El insumo ya tiene los valores nuevos: esta fila, vigente hoy y con el id
    más alto, pasa a ser la vigente sin tener que sincronizar.
    """
    fila = InsumoPrecio(
        insumo_id=insumo.id,
        precio=insumo.precio,
        presentacion_cantidad=insumo.presentacion_cantidad,
        vigente_desde=hoy(),
        origen=ORIGEN_MANUAL,
        estado=ESTADO_APROBADO,
        usuario_id=usuario_id,
        resuelto_en=_ahora(),
    )
    session.add(fila)
    return fila


async def _pendiente(session: AsyncSession, insumo_id: int) -> InsumoPrecio | None:
    return (
        await session.execute(
            select(InsumoPrecio)
            .where(InsumoPrecio.insumo_id == insumo_id, InsumoPrecio.estado == ESTADO_PROPUESTO)
            .order_by(InsumoPrecio.vigente_desde.desc(), InsumoPrecio.id.desc())
        )
    ).scalars().first()


async def proponer_desde_compra(session: AsyncSession, compra: Compra, filas: list[CompraDetalle]) -> None:
    """Propone el precio de cada línea de insumo que difiere del vigente (D5).

    Precio de la presentación = importe neto (sin IVA, con descuento) / cantidad.
    Queda una sola propuesta pendiente por insumo: la de fecha más nueva.
    """
    await session.flush()  # las filas necesitan id para vincularlas
    for fila in filas:
        if not fila.insumo_id or not fila.cantidad or fila.cantidad <= 0:
            continue
        insumo = await session.get(Insumos, fila.insumo_id)
        if insumo is None:
            continue
        precio = fila.importe_neto / fila.cantidad
        vigente = await precio_vigente(session, insumo.id, compra.fecha)
        if vigente is not None and abs(vigente.precio - precio) <= TOLERANCIA_PRECIO:
            continue

        nueva = InsumoPrecio(
            insumo_id=insumo.id,
            precio=precio,
            presentacion_cantidad=insumo.presentacion_cantidad,
            vigente_desde=compra.fecha,
            origen=ORIGEN_COMPRA,
            estado=ESTADO_PROPUESTO,
            compra_detalle_id=fila.id,
        )
        anterior = await _pendiente(session, insumo.id)
        if anterior is not None:
            if anterior.vigente_desde <= compra.fecha:
                anterior.estado = ESTADO_RECHAZADO
                anterior.resuelto_en = _ahora()
            else:
                nueva.estado = ESTADO_RECHAZADO
                nueva.resuelto_en = _ahora()
        session.add(nueva)
        await session.flush()


async def borrar_propuestas_de_compra(session: AsyncSession, compra_id: int) -> None:
    """Borra las propuestas pendientes de una compra que se va a borrar (D6)."""
    detalle_ids = select(CompraDetalle.id).where(CompraDetalle.compra_id == compra_id)
    await session.execute(
        delete(InsumoPrecio).where(
            InsumoPrecio.estado == ESTADO_PROPUESTO, InsumoPrecio.compra_detalle_id.in_(detalle_ids)
        )
    )


async def _propuesta_o_error(session: AsyncSession, precio_id: int) -> InsumoPrecio:
    fila = await session.get(InsumoPrecio, precio_id)
    if fila is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Precio no encontrado")
    if fila.estado != ESTADO_PROPUESTO:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f"El precio ya está {fila.estado.lower()}"
        )
    return fila


async def aprobar(
    session: AsyncSession,
    precio_id: int,
    usuario_id: int | None,
    precio: float | None = None,
    presentacion_cantidad: float | None = None,
    vigente_desde: date | None = None,
) -> InsumoPrecio:
    fila = await _propuesta_o_error(session, precio_id)
    precio = fila.precio if precio is None else precio
    presentacion_cantidad = fila.presentacion_cantidad if presentacion_cantidad is None else presentacion_cantidad
    vigente_desde = fila.vigente_desde if vigente_desde is None else vigente_desde
    # Se valida antes de tocar la fila: un error no deja la sesión a medias.
    if not presentacion_cantidad or presentacion_cantidad <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Indique la presentación para aprobar el precio"
        )
    if vigente_desde > hoy():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="La vigencia no puede ser posterior a hoy"
        )
    fila.precio = precio
    fila.presentacion_cantidad = presentacion_cantidad
    fila.vigente_desde = vigente_desde
    fila.estado = ESTADO_APROBADO
    fila.usuario_id = usuario_id
    fila.resuelto_en = _ahora()
    await sincronizar_vigente(session, fila.insumo)
    return fila


async def rechazar(session: AsyncSession, precio_id: int, usuario_id: int | None) -> InsumoPrecio:
    fila = await _propuesta_o_error(session, precio_id)
    fila.estado = ESTADO_RECHAZADO
    fila.usuario_id = usuario_id
    fila.resuelto_en = _ahora()
    return fila


# ── lecturas (D8) ───────────────────────────────────────────────────────────

def _consulta_con_contexto():
    """Filas del historial con su compra, proveedor y usuario, si los hay."""
    return (
        select(InsumoPrecio, Compra, Proveedor.nombre, User.email)
        .outerjoin(CompraDetalle, CompraDetalle.id == InsumoPrecio.compra_detalle_id)
        .outerjoin(Compra, Compra.id == CompraDetalle.compra_id)
        .outerjoin(Proveedor, Proveedor.id == Compra.proveedor_id)
        .outerjoin(User, User.id == InsumoPrecio.usuario_id)
    )


def _a_dict(fila: InsumoPrecio, compra: Compra | None, proveedor: str | None, usuario: str | None) -> dict:
    return {
        "id": fila.id,
        "insumo_id": fila.insumo_id,
        "precio": fila.precio,
        "presentacion_cantidad": fila.presentacion_cantidad,
        "precio_unitario": fila.precio_unitario,
        "vigente_desde": fila.vigente_desde,
        "origen": fila.origen,
        "estado": fila.estado,
        "usuario": usuario,
        "creado_en": fila.creado_en,
        "resuelto_en": fila.resuelto_en,
        "compra_id": compra.id if compra else None,
        "compra_numero": compra.numero if compra else None,
        "compra_fecha": compra.fecha if compra else None,
        "proveedor": proveedor,
    }


async def historial(session: AsyncSession, insumo_id: int) -> list[dict]:
    filas = await session.execute(
        _consulta_con_contexto()
        .where(InsumoPrecio.insumo_id == insumo_id)
        .order_by(InsumoPrecio.vigente_desde.desc(), InsumoPrecio.id.desc())
    )
    return [_a_dict(*f) for f in filas.all()]


async def propuestas_pendientes(session: AsyncSession) -> list[dict]:
    filas = await session.execute(
        _consulta_con_contexto()
        .where(InsumoPrecio.estado == ESTADO_PROPUESTO)
        .order_by(InsumoPrecio.vigente_desde.desc(), InsumoPrecio.id.desc())
    )
    resultado = []
    for fila, compra, proveedor, usuario in filas.all():
        insumo = fila.insumo
        actual = insumo.precio_unitario
        propuesto = fila.precio_unitario
        resultado.append({
            **_a_dict(fila, compra, proveedor, usuario),
            "insumo_nombre": insumo.nombre,
            "unidad_medida": insumo.unidad_medida,
            "precio_actual": insumo.precio,
            "presentacion_actual": insumo.presentacion_cantidad,
            "precio_unitario_actual": actual,
            "variacion_pct": round((propuesto / actual - 1) * 100, 2) if actual and propuesto is not None else None,
        })
    return resultado


async def insumos_con_propuesta(session: AsyncSession) -> set[int]:
    filas = await session.execute(
        select(InsumoPrecio.insumo_id).where(InsumoPrecio.estado == ESTADO_PROPUESTO).distinct()
    )
    return set(filas.scalars().all())
