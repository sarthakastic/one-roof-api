import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.phone import normalize_e164
from app.core.security import AuthUnavailableError, InvalidTokenError, verify_supabase_jwt
from app.modules.users.models import User
from app.modules.users.service import AccountDeletedError, provision_user

bearer = HTTPBearer(auto_error=False)

DbSession = Annotated[AsyncSession, Depends(get_db)]


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    if credentials is None:
        raise _unauthorized("Missing bearer token")
    try:
        claims = verify_supabase_jwt(credentials.credentials)
    except InvalidTokenError:
        raise _unauthorized("Invalid or expired token")
    except AuthUnavailableError:
        # Not a 401: the client signs the user out on 401.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Can't verify sign-in right now. Please try again."
        )

    try:
        user_id = uuid.UUID(claims["sub"])
        phone = normalize_e164(claims["phone"]) if claims.get("phone") else None
    except ValueError:
        raise _unauthorized("Invalid or expired token")
    email = claims.get("email") or None
    # Supabase's guest logins. They only ever get a sample flat.
    is_guest = claims.get("is_anonymous") is True
    if not phone and not email and not is_guest:
        raise _unauthorized("Token has no verified phone or email")

    try:
        return await provision_user(db, user_id, phone=phone, email=email, is_demo=is_guest)
    except AccountDeletedError:
        raise _unauthorized("This account was deleted")


CurrentUser = Annotated[User, Depends(get_current_user)]


async def get_real_user(user: CurrentUser) -> User:
    """For anything that would reach outside a visitor's own sample flat."""
    if user.is_demo:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "This isn't part of the demo. Log in to use it."
        )
    return user


RealUser = Annotated[User, Depends(get_real_user)]


async def get_optional_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User | None:
    """For pages that also work logged out. A bad token is still rejected."""
    return await get_current_user(db, credentials) if credentials else None


OptionalUser = Annotated[User | None, Depends(get_optional_user)]
