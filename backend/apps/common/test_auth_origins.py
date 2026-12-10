import pytest
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.tokens import RefreshToken


@pytest.fixture(autouse=True)
def trusted_frontend_origins(settings):
    settings.CORS_ALLOWED_ORIGINS = ["https://example.test", "http://localhost:5173"]
    settings.CORS_ALLOWED_ORIGIN_REGEXES = [
        r"^https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.example\.test$",
    ]


COOKIE_ENDPOINTS = [
    ("/api/auth/token/refresh/", "refresh_token"),
    ("/api/auth/logout/", "refresh_token"),
    ("/api/grove-admin/token/refresh/", "grove_admin_refresh"),
    ("/api/grove-admin/auth/logout/", "grove_admin_refresh"),
]


@pytest.mark.django_db
@pytest.mark.parametrize("path,cookie", COOKIE_ENDPOINTS)
@pytest.mark.parametrize("origin", [None, "null", "https://evil.test", "https://studio.example.test.evil.test"])
def test_cookie_actions_reject_missing_or_foreign_origins(api_client, path, cookie, origin):
    api_client.cookies[cookie] = "private-cookie-value"
    headers = {"HTTP_ORIGIN": origin} if origin is not None else {}
    response = api_client.post(path, {}, format="json", **headers)
    assert response.status_code == 403
    assert not response.cookies


@pytest.mark.django_db
@pytest.mark.parametrize("origin", ["https://example.test", "https://studio.example.test", "http://localhost:5173"])
def test_trusted_apex_tenant_and_local_origins_can_refresh(api_client, provider_user, origin):
    api_client.cookies["refresh_token"] = str(RefreshToken.for_user(provider_user))
    response = api_client.post("/api/auth/token/refresh/", {}, format="json", HTTP_ORIGIN=origin)
    assert response.status_code == 200
    assert response.data["access"]


@pytest.mark.django_db
@pytest.mark.parametrize("referer,allowed", [
    ("https://studio.example.test/dashboard?view=all", True),
    ("https://example.test/grove-admin/login", True),
    ("http://localhost:5173/login", False),
    ("https://evil.test/login", False),
    ("https://example.test@evil.test/login", False),
])
def test_missing_origin_requires_trusted_https_referer_for_cookies(api_client, provider_user, referer, allowed):
    api_client.cookies["refresh_token"] = str(RefreshToken.for_user(provider_user))
    response = api_client.post("/api/auth/token/refresh/", {}, format="json", HTTP_REFERER=referer)
    assert response.status_code == (200 if allowed else 403)


@pytest.mark.django_db
def test_foreign_origin_cannot_be_overridden_by_trusted_referer(api_client, provider_user):
    api_client.cookies["refresh_token"] = str(RefreshToken.for_user(provider_user))
    response = api_client.post(
        "/api/auth/token/refresh/", {}, format="json",
        HTTP_ORIGIN="null", HTTP_REFERER="https://example.test/login",
    )
    assert response.status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("path", [
    "/api/auth/login/", "/api/grove-admin/login/", "/api/clients/login/",
    "/api/clients/invite/accept/", "/api/auth/verify-email/",
])
def test_browser_cookie_issuance_rejects_hostile_origin_before_processing_payload(api_client, path):
    response = api_client.post(path, {}, format="json", HTTP_ORIGIN="https://evil.test")
    assert response.status_code == 403
    assert not response.cookies


@pytest.mark.django_db
def test_browser_fetch_metadata_without_origin_does_not_bypass_login_protection(api_client):
    response = api_client.post("/api/auth/login/", {}, format="json", HTTP_SEC_FETCH_SITE="cross-site")
    assert response.status_code == 403


@pytest.mark.django_db
def test_cookie_free_non_browser_login_remains_available(api_client, provider_user):
    response = api_client.post("/api/auth/login/", {
        "email": provider_user.email, "password": "password123",
    }, format="json")
    assert response.status_code == 200
    assert response.cookies["refresh_token"]


@pytest.mark.django_db
def test_trusted_logout_works_even_with_stale_access_header(api_client, provider_user):
    refresh = RefreshToken.for_user(provider_user)
    api_client.cookies["refresh_token"] = str(refresh)
    api_client.credentials(HTTP_AUTHORIZATION="Bearer expired-or-invalid")
    response = api_client.post("/api/auth/logout/", {}, format="json", HTTP_ORIGIN="https://example.test")
    assert response.status_code == 200
    assert response.cookies["refresh_token"]["max-age"] == 0


@pytest.mark.django_db
def test_admin_refresh_requires_both_trusted_origin_and_valid_admin(api_client):
    admin = get_user_model().objects.create_superuser(
        email="admin@example.test", password="test-only", display_name="Administrator",
    )
    api_client.cookies["grove_admin_refresh"] = str(RefreshToken.for_user(admin))
    response = api_client.post("/api/grove-admin/token/refresh/", {}, format="json", HTTP_ORIGIN="https://example.test")
    assert response.status_code == 200
    assert response.data["access"]
