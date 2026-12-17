"""Supabase Auth access-token verification.

Supabase issues user access tokens as JWTs. Projects using JWT signing keys sign
them with ES256 or RS256; the public keys are published at
``{SUPABASE_URL}/auth/v1/.well-known/jwks.json``. Legacy projects sign with a
shared HS256 secret, accepted only when ``SUPABASE_JWT_SECRET`` is set.

Checks performed on every token:
  * signature, using an algorithm from an explicit allow-list (never ``none``)
  * ``exp`` (with small leeway), ``iss`` == ``{SUPABASE_URL}/auth/v1``,
    ``aud`` == ``authenticated``
  * ``sub`` is a UUID and ``role`` is ``authenticated``
  * anonymous users are rejected unless explicitly allowed

Authorization decisions never use ``user_metadata`` (user-editable).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import jwt
import structlog
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Integration, Settings, get_settings
from app.core.exceptions import AuthenticationError, ExternalServiceError

logger = structlog.get_logger(__name__)

ASYMMETRIC_ALGORITHMS = frozenset({"ES256", "RS256"})
LEGACY_ALGORITHM = "HS256"
_INVALID = "Invalid or expired access token."


@dataclass(frozen=True, slots=True)
class CurrentUser:
    id: uuid.UUID
    email: str | None
    is_anonymous: bool
    session_id: str | None
    claims: dict[str, Any] = field(repr=False)


class SigningKeySource(Protocol):
    """Anything that resolves a token to its verification key (PyJWKClient does)."""

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK: ...


class SupabaseJWTVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        key_source: SigningKeySource | None,
        legacy_secret: str | None = None,
        leeway_seconds: int = 30,
        allow_anonymous: bool = False,
    ) -> None:
        self._issuer = issuer
        self._audience = audience
        self._key_source = key_source
        self._legacy_secret = legacy_secret
        self._leeway = leeway_seconds
        self._allow_anonymous = allow_anonymous

    @classmethod
    def from_settings(cls, settings: Settings) -> SupabaseJWTVerifier:
        settings.require(Integration.SUPABASE)
        assert settings.supabase_jwks_url and settings.supabase_auth_issuer  # noqa: S101
        key_source = jwt.PyJWKClient(
            settings.supabase_jwks_url,
            cache_jwk_set=True,
            lifespan=settings.auth_jwks_cache_seconds,
            timeout=5,
        )
        return cls(
            issuer=settings.supabase_auth_issuer,
            audience=settings.auth_jwt_audience,
            key_source=key_source,
            legacy_secret=(
                settings.supabase_jwt_secret.get_secret_value()
                if settings.supabase_jwt_secret
                else None
            ),
            leeway_seconds=settings.auth_jwt_leeway_seconds,
            allow_anonymous=settings.auth_allow_anonymous_users,
        )

    async def _resolve_key(self, token: str, alg: str) -> Any:
        if alg in ASYMMETRIC_ALGORITHMS:
            if self._key_source is None:
                raise AuthenticationError(_INVALID)
            try:
                # PyJWKClient uses blocking urllib; keep it off the event loop.
                signing_key = await asyncio.to_thread(
                    self._key_source.get_signing_key_from_jwt, token
                )
            except jwt.PyJWKClientConnectionError as exc:
                logger.error("jwks_fetch_failed", error=str(exc))
                raise ExternalServiceError("Could not verify the access token right now.") from exc
            except jwt.PyJWKClientError as exc:  # unknown kid, malformed JWKS…
                raise AuthenticationError(_INVALID) from exc
            return signing_key.key
        if alg == LEGACY_ALGORITHM and self._legacy_secret:
            return self._legacy_secret
        raise AuthenticationError(_INVALID)

    async def verify(self, token: str) -> CurrentUser:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthenticationError(_INVALID) from exc

        alg = header.get("alg")
        if not isinstance(alg, str):
            raise AuthenticationError(_INVALID)
        key = await self._resolve_key(token, alg)

        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[alg],  # exactly the one we resolved a key for
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": ["exp", "sub", "aud", "iss"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError("Access token has expired.") from exc
        except jwt.PyJWTError as exc:
            raise AuthenticationError(_INVALID) from exc

        if claims.get("role") != "authenticated":
            raise AuthenticationError(_INVALID)
        try:
            user_id = uuid.UUID(str(claims["sub"]))
        except ValueError as exc:
            raise AuthenticationError(_INVALID) from exc

        is_anonymous = bool(claims.get("is_anonymous", False))
        if is_anonymous and not self._allow_anonymous:
            raise AuthenticationError("Anonymous sessions cannot access this API.")

        return CurrentUser(
            id=user_id,
            email=claims.get("email") or None,
            is_anonymous=is_anonymous,
            session_id=claims.get("session_id"),
            claims=claims,
        )


# --- FastAPI dependencies -----------------------------------------------------

_bearer = HTTPBearer(auto_error=False, description="Supabase Auth access token")


def get_jwt_verifier(
    request: Request, settings: Settings = Depends(get_settings)
) -> SupabaseJWTVerifier:
    # One verifier per app so the JWKS cache is shared across requests.
    verifier = getattr(request.app.state, "jwt_verifier", None)
    if verifier is None:
        verifier = SupabaseJWTVerifier.from_settings(settings)
        request.app.state.jwt_verifier = verifier
    return verifier


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    verifier: SupabaseJWTVerifier = Depends(get_jwt_verifier),
) -> CurrentUser:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AuthenticationError("Missing bearer access token.")
    user = await verifier.verify(credentials.credentials)
    structlog.contextvars.bind_contextvars(user_id=str(user.id))
    request.state.user = user
    return user
