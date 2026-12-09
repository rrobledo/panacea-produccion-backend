"""Configuración de costos: mano de obra por mes (mano-obra-configurable D5)."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_session
from app.models.mano_obra import Personal
from app.schemas.mano_obra import ManoObraMesRead, ManoObraMesWrite, PersonalRead, PersonalWrite
from app.services import mano_obra_service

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
