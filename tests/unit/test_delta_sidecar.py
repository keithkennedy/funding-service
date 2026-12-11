import hashlib
import hmac
import time

import pytest
from pydantic import ValidationError

from app.config import ProdConfig, TestConfig
from app.deliver_grant_funding.routes.api.delta_forms import _require_sidecar_api_auth, _verify_session_signature


def _base_env_kwargs() -> dict[str, object]:
    return {
        "SECRET_KEY": "test-secret",
        "SERVER_NAME": "example.test",
        "AWS_S3_BUCKET_NAME": "bucket",
        "DATABASE_HOST": "localhost",
        "DATABASE_PORT": 5432,
        "DATABASE_NAME": "db",
        "DATABASE_SECRET": {"username": "u", "password": "p"},
        "GOVUK_NOTIFY_API_KEY": "k",
        "GOVUK_NOTIFY_CALLBACK_TOKEN": "t",
        "AZURE_AD_CLIENT_ID": "cid",
        "AZURE_AD_CLIENT_SECRET": "csec",
        "AZURE_AD_TENANT_ID": "tid",
        "INTERNAL_DOMAINS": ("@communities.gov.uk",),
        "JIRA_DATA_CONNECTOR_API_TOKEN": "jira",
    }


def test_prod_config_rejects_delta_sidecar_mode() -> None:
    with pytest.raises(ValidationError, match="cannot be enabled in production"):
        ProdConfig(
            **_base_env_kwargs(),  # type: ignore[arg-type]
            DELTA_SIDECAR_MODE=True,
            DELTA_SIDECAR_SHARED_SECRET="secret",
        )


def test_test_config_requires_shared_secret_in_sidecar_mode() -> None:
    with pytest.raises(ValidationError, match="DELTA_SIDECAR_SHARED_SECRET"):
        TestConfig(
            **_base_env_kwargs(),  # type: ignore[arg-type]
            DELTA_SIDECAR_MODE=True,
        )


def test_test_config_configures_https_frame_ancestors_in_sidecar_mode() -> None:
    cfg = TestConfig(
        **_base_env_kwargs(),  # type: ignore[arg-type]
        DELTA_SIDECAR_MODE=True,
        DELTA_SIDECAR_ALLOWED_ORIGIN="https://delta.test.communities.gov.uk",
        DELTA_SIDECAR_SHARED_SECRET="top-secret",
    )
    assert cfg.SERVER_NAME is None
    assert cfg.TALISMAN_FRAME_OPTIONS is None
    assert cfg.TALISMAN_SESSION_COOKIE_SECURE is True
    assert cfg.JIRA_DATA_CONNECTOR_API_TOKEN != "jira"
    assert len(cfg.JIRA_DATA_CONNECTOR_API_TOKEN) == 64
    assert cfg.GOVUK_NOTIFY_CALLBACK_TOKEN != "t"
    assert len(cfg.GOVUK_NOTIFY_CALLBACK_TOKEN) == 64
    assert cfg.TALISMAN_CONTENT_SECURITY_POLICY["frame-ancestors"] == [
        "'self'",
        "https://delta.test.communities.gov.uk",
    ]


def test_sidecar_api_auth_validates_bearer_token(app) -> None:
    app.config["DELTA_SIDECAR_SHARED_SECRET"] = "my-secret"
    with app.test_request_context("/deliver/api/v1/delta/forms", headers={"Authorization": "Bearer my-secret"}):
        _require_sidecar_api_auth()

    with app.test_request_context("/deliver/api/v1/delta/forms", headers={"Authorization": "Bearer wrong"}):
        with pytest.raises(Exception) as exc_info:
            _require_sidecar_api_auth()
        assert getattr(exc_info.value, "code", None) == 401


def test_sidecar_session_signature_verification(app) -> None:
    secret = "my-secret"
    app.config["DELTA_SIDECAR_SHARED_SECRET"] = secret
    ts = int(time.time())
    next_path = "/deliver/grant/123/monitoring-report/456/sections"
    sig = hmac.new(secret.encode("utf-8"), f"alice\n{next_path}\n{ts}".encode("utf-8"), hashlib.sha256).hexdigest()

    with app.test_request_context(f"/deliver/api/v1/delta/session?user=alice&next={next_path}&ts={ts}&sig={sig}"):
        _verify_session_signature("alice", next_path)

    with app.test_request_context(f"/deliver/api/v1/delta/session?user=alice&next={next_path}&ts={ts - 500}&sig={sig}"):
        with pytest.raises(Exception) as exc_info:
            _verify_session_signature("alice", next_path)
        assert getattr(exc_info.value, "code", None) == 403
