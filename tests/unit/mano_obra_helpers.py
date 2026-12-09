"""Helpers para cargar la mano de obra del mes en los tests (mano-obra-configurable)."""

from app.models.mano_obra import ManoObraPeriodo, Personal, PersonalHoras
from app.services import mano_obra_service


async def configurar_mano_obra(session, costo_hora: float, periodo=None):
    """Mano de obra del mes con un costo por hora exacto: 1 persona, 100 h, sin cargas."""
    periodo = periodo or mano_obra_service.periodo_actual()
    persona = Personal(nombre="Operario", activo=True)
    session.add(persona)
    session.add(
        ManoObraPeriodo(
            periodo=periodo, sueldo_bruto_promedio=costo_hora * 100, pct_cargas=0, pct_sac=0, pct_vacaciones=0
        )
    )
    await session.flush()
    session.add(PersonalHoras(personal_id=persona.id, periodo=periodo, horas=100))
    await session.commit()
