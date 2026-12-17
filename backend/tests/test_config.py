import pytest
from pydantic import ValidationError

from app.core.config import Integration
from app.core.exceptions import ConfigurationError
from tests.conftest import make_settings


def test_cors_origins_parsed_from_csv() -> None:
    s = make_settings(cors_allowed_origins=" http://a.com/ , http://b.com ,")
    assert s.cors_allowed_origins == ["http://a.com", "http://b.com"]


def test_blank_secrets_are_unconfigured() -> None:
    s = make_settings(openai_api_key="", openai_model="")
    assert s.openai_api_key is None
    assert s.integration_status()[Integration.OPENAI] is False


def test_secrets_are_masked_in_repr() -> None:
    s = make_settings(supabase_secret_key="super-secret")
    assert "super-secret" not in repr(s)
    assert "super-secret" not in str(s.model_dump())


def test_require_raises_configuration_error() -> None:
    with pytest.raises(ConfigurationError) as exc:
        make_settings().require(Integration.TAVILY)
    assert exc.value.status_code == 503
    assert exc.value.details == {"integration": "tavily"}


def test_require_passes_when_configured() -> None:
    make_settings(tavily_api_key="x").require(Integration.TAVILY)


def test_production_rejects_wildcard_cors() -> None:
    with pytest.raises(ValidationError, match="must not contain"):
        make_settings(app_env="production", cors_allowed_origins="*")


def test_production_rejects_debug() -> None:
    with pytest.raises(ValidationError, match="APP_DEBUG"):
        make_settings(app_env="production", app_debug=True)


def test_invalid_log_level_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(log_level="LOUD")


def test_production_requires_memory() -> None:
    with pytest.raises(ValidationError, match="HINDSIGHT_BASE_URL"):
        make_settings(app_env="production", cors_allowed_origins="https://app.example.com")


def test_bank_prefix_is_validated() -> None:
    with pytest.raises(ValidationError):
        make_settings(hindsight_bank_prefix="Bad Prefix!")
    assert make_settings(hindsight_base_url="http://h:8888/").hindsight_base_url == "http://h:8888"
