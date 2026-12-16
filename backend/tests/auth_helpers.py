"""Test helpers: a local ES256 signing key standing in for Supabase's JWKS."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec

ISSUER = "https://test-ref.supabase.co/auth/v1"
AUDIENCE = "authenticated"
KID = "test-key-1"

_private_key = ec.generate_private_key(ec.SECP256R1())
_public_jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(_private_key.public_key()))
_public_jwk |= {"kid": KID, "alg": "ES256", "use": "sig"}


class FakeKeySource:
    """Behaves like jwt.PyJWKClient for a single known key."""

    def __init__(self) -> None:
        self.calls = 0

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        self.calls += 1
        kid = jwt.get_unverified_header(token).get("kid")
        if kid != KID:
            raise jwt.PyJWKClientError(f"Unable to find a signing key that matches: {kid!r}")
        return jwt.PyJWK(_public_jwk)


def make_token(
    user_id: uuid.UUID | str | None = None,
    *,
    key: Any = None,
    alg: str = "ES256",
    kid: str = KID,
    expires_in: int = 3600,
    **claim_overrides: Any,
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": str(user_id or uuid.uuid4()),
        "role": "authenticated",
        "email": "user@example.com",
        "iat": now,
        "exp": now + expires_in,
        "session_id": str(uuid.uuid4()),
        "is_anonymous": False,
    }
    for k, v in claim_overrides.items():
        if v is None:
            claims.pop(k, None)
        else:
            claims[k] = v
    return jwt.encode(claims, key or _private_key, algorithm=alg, headers={"kid": kid})


def other_private_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
