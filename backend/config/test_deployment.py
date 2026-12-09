import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from django.db import OperationalError


@pytest.mark.django_db
def test_readiness_checks_dependencies_without_exposing_details(client):
    healthy = client.get("/api/health/")
    assert healthy.status_code == 200
    assert healthy.json() == {"status": "ok"}
    assert healthy["Cache-Control"] == "no-store"
    with patch("config.health.cache.get", side_effect=ConnectionError("private-cache-address")):
        unhealthy = client.get("/api/health/")
    assert unhealthy.status_code == 503
    assert unhealthy.json() == {"status": "unavailable"}
    with patch("config.health.connection.cursor", side_effect=OperationalError("secret-database-detail")):
        assert client.get("/api/health/").json() == {"status": "unavailable"}


def production_env():
    return {
        **os.environ,
        "SECRET_KEY": "a-stable-non-production-key-only-for-this-configuration-test",
        "DEBUG": "False", "APP_DOMAIN": "example.co.in",
        "FRONTEND_URL": "https://example.co.in", "API_HOSTNAME": "gateway.example.co.in",
        "ALLOWED_HOSTS": ".example.co.in,localhost", "COOKIE_DOMAIN": ".example.co.in",
        "DEFAULT_FROM_EMAIL": "App <notifications@example.co.in>",
        "EMAIL_BACKEND": "apps.common.email.backends.ResendEmailBackend",
        "RESEND_API_KEY": "test-only", "STORAGE_PROVIDER": "supabase",
        "STORAGE_PRIVATE_BUCKET": "private", "STORAGE_PUBLIC_BUCKET": "branding",
        "STORAGE_PUBLIC_BASE_URL": "https://storage.example.com/branding",
        "SUPABASE_S3_ENDPOINT_URL": "https://storage.example.com/s3",
        "SUPABASE_S3_REGION": "test-region", "SUPABASE_S3_ACCESS_KEY_ID": "test-only",
        "SUPABASE_S3_SECRET_ACCESS_KEY": "test-only", "LEGACY_STORAGE_PROVIDER": "",
        "LEGACY_STORAGE_BUCKET": "",
    }


def load_production(overrides=None):
    env = production_env()
    env.update(overrides or {})
    return subprocess.run(
        [sys.executable, "-c", "import json; from config import production as s; print(json.dumps({'hosts': s.ALLOWED_HOSTS, 'cors': s.CORS_ALLOWED_ORIGINS, 'regex': s.CORS_ALLOWED_ORIGIN_REGEXES, 'csrf': s.CSRF_TRUSTED_ORIGINS, 'ws': s.WEBSOCKET_ALLOWED_ORIGINS, 'reserved': sorted(s.TENANT_RESERVED_SUBDOMAINS), 'handlers': list(s.LOGGING['handlers'])}))"],
        cwd=Path(__file__).resolve().parent.parent,
        env=env, capture_output=True, text=True, timeout=15,
    )


def test_production_settings_follow_configured_domain():
    import re
    result = load_production()
    assert result.returncode == 0, result.stderr
    values = json.loads(result.stdout)
    assert values["cors"] == ["https://example.co.in"]
    assert "https://*.example.co.in" in values["csrf"]
    assert "https://.example.co.in" in values["ws"]
    assert "gateway" in values["reserved"]
    assert values["handlers"] == ["console"]
    pattern = values["regex"][0]
    assert re.fullmatch(pattern, "https://team-1.example.co.in")
    assert not re.fullmatch(pattern, "https://team.example.co.in.evil.test")
    assert not re.fullmatch(pattern, "https://nested.team.example.co.in")


@pytest.mark.parametrize("overrides,error", [
    ({"DEBUG": "True"}, "DEBUG must be False"),
    ({"RESEND_API_KEY": ""}, "RESEND_API_KEY"),
    ({"STORAGE_PRIVATE_BUCKET": "branding"}, "separate storage buckets"),
    ({"FRONTEND_URL": "http://example.co.in"}, "HTTPS origin"),
    ({"LEGACY_STORAGE_PROVIDER": "s3"}, "both LEGACY_STORAGE_PROVIDER"),
])
def test_incomplete_or_unsafe_production_configuration_fails_early(overrides, error):
    result = load_production(overrides)
    assert result.returncode != 0
    assert error in result.stderr
