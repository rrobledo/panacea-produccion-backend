from fastapi import Depends, Header, HTTPException, status
from jose import JWTError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import passport
from app.auth.utils import decode_token
from app.deps import get_session
from app.models.user import User


def require_role(*roles: str):
    def check(current_user: User = passport.authenticate("jwt")) -> User:
        if current_user.role not in roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="insufficient role")
        return current_user

    return check


def require_authenticated():
    """Any valid JWT is accepted regardless of its `role` claim.

    Used by the CRM routers, which used to be gated by `require_role(*CRM_ROLES)`
    — that role restriction was explicitly removed while keeping the JWT
    requirement itself, per a follow-up request (see
    openspec/changes/crm-comercial-integrado/tasks.md).
    """

    def check(current_user: User = passport.authenticate("jwt")) -> User:
        return current_user

    return check


async def usuario_opcional(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> User | None:
    """El usuario del `Authorization: Bearer` si es válido; si no, None.

    Para registrar quién hizo un cambio en rutas que hoy no exigen login
    (`/costos`). Un token ausente, vencido o inválido no da 401: solo deja el
    cambio sin usuario (historico-precios-insumos, design.md D4).
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    try:
        payload = decode_token(authorization[7:].strip())
        return await session.get(User, int(payload["sub"]))
    except (JWTError, KeyError, ValueError, TypeError):
        return None
