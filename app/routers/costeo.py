from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import usuario_opcional
from app.deps import get_session
from app.models.user import User
from app.services import cierre_service, costeo_service
from app.services.mano_obra_service import parse_periodo

router = APIRouter(tags=["costeo"])


@router.get("/costos_materia_prima")
async def list_costos_materia_prima(
    cantidad_lotes: int | None = None,
    lote_produccion: int | None = None,
    utilidad: float | None = None,
    precio_actual: float | None = None,
    session: AsyncSession = Depends(get_session),
):
    return await costeo_service.get_all_cost(session, cantidad_lotes, lote_produccion, utilidad, precio_actual)


@router.get("/costos_materia_prima/{producto_id}")
async def get_costos_materia_prima(
    producto_id: int,
    cantidad_lotes: int | None = None,
    lote_produccion: int | None = None,
    utilidad: float | None = None,
    precio_actual: float | None = None,
    periodo: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    return await costeo_service.get_cost_del_mes(
        session, producto_id, parse_periodo(periodo),
        cantidad_lotes=cantidad_lotes, lote_produccion=lote_produccion,
        utilidad=utilidad, precio_actual=precio_actual,
    )


@router.get("/precio_productos")
async def get_precio_productos(
    mes: int | None = None, periodo: str | None = None, session: AsyncSession = Depends(get_session)
):
    return await costeo_service.get_precio_productos(session, mes, parse_periodo(periodo) if periodo else None)


@router.get("/precios-sugeridos")
async def get_precios_sugeridos(periodo: str | None = None, session: AsyncSession = Depends(get_session)):
    return await costeo_service.get_precios_sugeridos(session, parse_periodo(periodo))


# ── Cierre mensual (cierre-mensual-costos D7) ──────────────────────────────


@router.get("/cierre/{periodo}")
async def get_cierre(periodo: str, session: AsyncSession = Depends(get_session)):
    return await cierre_service.estado(session, parse_periodo(periodo))


@router.post("/cierre/{periodo}/cerrar")
async def cerrar_mes(
    periodo: str,
    session: AsyncSession = Depends(get_session),
    usuario: User | None = Depends(usuario_opcional),
):
    return await cierre_service.cerrar(session, parse_periodo(periodo), usuario.id if usuario else None)


@router.post("/cierre/{periodo}/reabrir")
async def reabrir_mes(
    periodo: str,
    session: AsyncSession = Depends(get_session),
    usuario: User | None = Depends(usuario_opcional),
):
    return await cierre_service.reabrir(session, parse_periodo(periodo), usuario.id if usuario else None)


@router.get("/cierre/{periodo}/resumen")
async def get_resumen(periodo: str, session: AsyncSession = Depends(get_session)):
    return await cierre_service.resumen(session, parse_periodo(periodo))
