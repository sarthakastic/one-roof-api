import logging
import ssl
from functools import lru_cache
from typing import Any

import certifi
import jwt
from jwt import PyJWKClient

from app.core.config import get_settings


logger = logging.getLogger(__name__)


class InvalidTokenError(Exception):
    pass


class AuthUnavailableError(Exception):
    """Supabase's signing keys can't be fetched, so no token can be checked."""


@lru_cache
def get_jwks_client() -> PyJWKClient:
    # python.org builds on macOS ship without root certificates, so use certifi's.
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    return PyJWKClient(
        get_settings().supabase_jwks_url,
        cache_keys=True,
        lifespan=3600,
        ssl_context=ssl_context,
    )


def verify_supabase_jwt(token: str, jwks_client: PyJWKClient | None = None) -> dict[str, Any]:
    settings = get_settings()
    client = jwks_client or get_jwks_client()
    try:
        signing_key = client.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["ES256", "RS256"],
            audience=settings.supabase_jwt_audience,
            issuer=settings.supabase_issuer,
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
    except jwt.PyJWKClientConnectionError as exc:
        logger.error("Could not fetch Supabase signing keys: %s", exc)
        raise AuthUnavailableError(str(exc)) from exc
    except jwt.PyJWTError as exc:
        logger.info("Rejected token: %s", exc)
        raise InvalidTokenError(str(exc)) from exc
