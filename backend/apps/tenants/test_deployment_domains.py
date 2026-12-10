import asyncio

import pytest
from channels.security.websocket import OriginValidator
from channels.testing import WebsocketCommunicator
from django.http import JsonResponse
from django.test import RequestFactory, override_settings

from apps.tenants.domains import tenant_slug_for_host
from apps.tenants.middleware import TenantMiddleware


@pytest.mark.parametrize("host,expected", [
    ("studio.example.co.in", "studio"),
    ("TEAM-1.EXAMPLE.CO.IN:8443", "team-1"),
    ("example.co.in", None),
    ("www.example.co.in", None),
    ("api.example.co.in", None),
    ("admin.example.co.in", None),
    ("nested.studio.example.co.in", None),
    ("studio.example.co.in.evil.test", None),
    ("bad_label.example.co.in", None),
    ("127.0.0.1:8000", None),
    ("[::1]:8000", None),
])
@override_settings(APP_DOMAIN="example.co.in")
def test_tenants_are_bound_to_configured_domain(host, expected):
    assert tenant_slug_for_host(host) == expected


@pytest.mark.django_db
@override_settings(APP_DOMAIN="example.co.in", ALLOWED_HOSTS=[".example.co.in"])
def test_gateway_header_and_manifest_host_resolve_same_tenant(tenant):
    middleware = TenantMiddleware(lambda req: JsonResponse({"tenant": str(req.tenant.id)}))
    factory = RequestFactory()
    direct = factory.get("/manifest.json", HTTP_HOST=f"{tenant.slug}.example.co.in")
    api = factory.get("/api/tenants/info/", HTTP_HOST="api.example.co.in", HTTP_X_TENANT_SLUG=tenant.slug)
    assert middleware(direct).content == middleware(api).content
    assert direct.tenant == api.tenant == tenant


@pytest.mark.django_db
@override_settings(APP_DOMAIN="example.com", ALLOWED_HOSTS=[".example.com"])
def test_conflicting_host_header_does_not_switch_workspace(tenant):
    request = RequestFactory().get("/api/requests/", HTTP_HOST=f"{tenant.slug}.example.com", HTTP_X_TENANT_SLUG="another-workspace")
    response = TenantMiddleware(lambda req: JsonResponse({"unexpected": True}))(request)
    assert response.status_code == 400


@pytest.mark.django_db
def test_unknown_explicit_tenant_never_becomes_global_context():
    request = RequestFactory().get("/api/requests/", HTTP_X_TENANT_SLUG="missing-workspace")
    response = TenantMiddleware(lambda req: JsonResponse({"unexpected": True}))(request)
    assert response.status_code == 404


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("origin,accepted", [
    ("https://example.com", True),
    ("https://studio.example.com", True),
    ("https://studio.example.com.evil.test", False),
    ("http://studio.example.com", False),
    ("https://evil.test", False),
    (None, False),
])
def test_websocket_origins_follow_frontend_not_api_host(origin, accepted):
    async def connected(scope, receive, send):
        await receive()
        await send({"type": "websocket.accept"})
        await receive()

    async def probe():
        app = OriginValidator(connected, ["https://example.com", "https://.example.com"])
        headers = [(b"origin", origin.encode())] if origin else []
        socket = WebsocketCommunicator(app, "/ws/feed/", headers=headers)
        result, _ = await socket.connect()
        await socket.disconnect()
        return result

    assert asyncio.run(probe()) is accepted


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("suspended", [False, True])
def test_websocket_auth_rejects_suspended_workspace(tenant, provider_user, provider_membership, suspended):
    from rest_framework_simplejwt.tokens import RefreshToken
    from apps.tenants.ws_middleware import JWTTenantAuthMiddleware

    tenant.is_suspended = suspended
    tenant.save(update_fields=["is_suspended"])
    token = str(RefreshToken.for_user(provider_user).access_token)

    async def connected(scope, receive, send):
        await receive()
        await send({"type": "websocket.accept"})
        await receive()

    async def probe():
        socket = WebsocketCommunicator(
            JWTTenantAuthMiddleware(connected),
            f"/ws/feed/?token={token}&tenant={tenant.slug}",
        )
        result, _ = await socket.connect()
        await socket.disconnect()
        return result

    assert asyncio.run(probe()) is (not suspended)
