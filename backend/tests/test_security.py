import base64
import json
import uuid

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

from app.core.exceptions import AuthenticationError, ConfigurationError, ExternalServiceError
from app.core.security import CurrentUser, SupabaseJWTVerifier, get_current_user, get_jwt_verifier
from app.main import create_app
from tests.auth_helpers import (
    AUDIENCE,
    ISSUER,
    FakeKeySource,
    auth_header,
    make_token,
    other_private_key,
)
from tests.conftest import make_settings


def verifier(**kw: object) -> SupabaseJWTVerifier:
    args: dict[str, object] = {
        "issuer": ISSUER,
        "audience": AUDIENCE,
        "key_source": FakeKeySource(),
    }
    args.update(kw)
    return SupabaseJWTVerifier(**args)  # type: ignore[arg-type]


async def test_valid_token() -> None:
    uid = uuid.uuid4()
    user = await verifier().verify(make_token(uid, email="a@b.co"))
    assert user.id == uid
    assert user.email == "a@b.co"
    assert user.is_anonymous is False
    assert user.claims["sub"] == str(uid)


@pytest.mark.parametrize(
    ("token_kwargs", "message"),
    [
        ({"expires_in": -3600}, "expired"),
        ({"aud": "something-else"}, "Invalid"),
        ({"iss": "https://evil.supabase.co/auth/v1"}, "Invalid"),
        ({"role": "service_role"}, "Invalid"),
        ({"role": None}, "Invalid"),
        ({"sub": "not-a-uuid"}, "Invalid"),
        ({"sub": None}, "Invalid"),
        ({"exp": None}, "Invalid"),
        ({"kid": "unknown-kid"}, "Invalid"),
        ({"key": other_private_key()}, "Invalid"),  # forged signature
        ({"is_anonymous": True}, "Anonymous"),
    ],
)
async def test_rejected_tokens(token_kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(AuthenticationError, match=message):
        await verifier().verify(make_token(**token_kwargs))  # type: ignore[arg-type]


async def test_anonymous_allowed_when_configured() -> None:
    user = await verifier(allow_anonymous=True).verify(make_token(is_anonymous=True))
    assert user.is_anonymous is True


async def test_small_clock_skew_within_leeway_is_accepted() -> None:
    await verifier(leeway_seconds=30).verify(make_token(expires_in=-5))


async def test_alg_none_rejected() -> None:
    def b64(d: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": str(uuid.uuid4()),
        "exp": 9999999999,
        "role": "authenticated",
    }
    token = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64(claims)}."
    with pytest.raises(AuthenticationError):
        await verifier().verify(token)


async def test_hs256_rejected_without_legacy_secret() -> None:
    token = make_token(key="shared-secret-at-least-32-bytes-long!!", alg="HS256")
    with pytest.raises(AuthenticationError):
        await verifier().verify(token)


async def test_hs256_accepted_with_legacy_secret() -> None:
    secret = "shared-secret-at-least-32-bytes-long!!"
    token = make_token(key=secret, alg="HS256")
    user = await verifier(legacy_secret=secret).verify(token)
    assert user.claims["role"] == "authenticated"


async def test_hs256_key_confusion_with_public_key_rejected() -> None:
    # Classic attack: sign HS256 using the public key as the HMAC secret.
    token = make_token(key="-----BEGIN PUBLIC KEY-----fake-padding-to-32b", alg="HS256")
    with pytest.raises(AuthenticationError):
        await verifier().verify(token)


async def test_garbage_token_rejected() -> None:
    with pytest.raises(AuthenticationError):
        await verifier().verify("not.a.jwt")


async def test_jwks_outage_is_502_not_401() -> None:
    import jwt as pyjwt

    class Down:
        def get_signing_key_from_jwt(self, token: str) -> pyjwt.PyJWK:
            raise pyjwt.PyJWKClientConnectionError("connection refused")

    with pytest.raises(ExternalServiceError):
        await verifier(key_source=Down()).verify(make_token())


def test_from_settings_requires_supabase_url() -> None:
    with pytest.raises(ConfigurationError):
        SupabaseJWTVerifier.from_settings(make_settings())


def test_from_settings_derives_issuer_and_jwks_url() -> None:
    s = make_settings(supabase_url="https://abc.supabase.co/")
    v = SupabaseJWTVerifier.from_settings(s)
    assert v._issuer == "https://abc.supabase.co/auth/v1"
    assert v._key_source.uri == "https://abc.supabase.co/auth/v1/.well-known/jwks.json"  # type: ignore[union-attr]


# --- HTTP dependency ------------------------------------------------------------


def _client() -> TestClient:
    app = create_app(make_settings())
    router = APIRouter()

    @router.get("/_t/whoami")
    async def whoami(user: CurrentUser = Depends(get_current_user)) -> dict[str, str]:
        return {"id": str(user.id)}

    app.include_router(router)
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier()
    return TestClient(app)


def test_missing_token_is_401_with_challenge() -> None:
    resp = _client().get("/_t/whoami")
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"
    assert resp.json()["error"]["code"] == "unauthenticated"


def test_wrong_scheme_is_401() -> None:
    resp = _client().get("/_t/whoami", headers={"Authorization": "Basic abc"})
    assert resp.status_code == 401


def test_valid_token_over_http() -> None:
    uid = uuid.uuid4()
    resp = _client().get("/_t/whoami", headers=auth_header(make_token(uid)))
    assert resp.status_code == 200
    assert resp.json() == {"id": str(uid)}


def test_auth_unconfigured_is_503() -> None:
    app = create_app(make_settings())

    @app.get("/_t/whoami")
    async def whoami(user: CurrentUser = Depends(get_current_user)) -> dict[str, str]:
        return {"id": str(user.id)}

    resp = TestClient(app).get("/_t/whoami", headers=auth_header(make_token()))
    assert resp.status_code == 503
    assert resp.json()["error"]["details"] == {"integration": "supabase"}
