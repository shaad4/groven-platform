from django.http import JsonResponse
from rest_framework_simplejwt.authentication import JWTAuthentication

from apps.tenants.models import Tenant, TenantMembership
from apps.tenants.domains import tenant_slug_for_host, valid_tenant_slug

SKIP_MEMBERSHIP_CHECK_PATHS = {
    "/api/auth/token/refresh/",
    "/api/auth/logout/",
}

EXCLUDED_FROM_SUSPENSION_CHECK = {
    "/api/auth/memberships/",
    "/api/auth/me/",
}


class TenantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        host_slug = tenant_slug_for_host(request.get_host())
        header_slug = request.headers.get("X-Tenant-Slug")
        request.tenant = None
        if header_slug and (not valid_tenant_slug(header_slug) or (host_slug and header_slug != host_slug)):
            return JsonResponse({"success": False, "message": "Invalid workspace context."}, status=400)
        slug = host_slug or header_slug
        if slug:
            try:
                request.tenant = Tenant.objects.get(slug=slug, is_active=True)
            except Tenant.DoesNotExist:
                return JsonResponse({"success": False, "message": "Workspace not found."}, status=404)

        if (
            request.tenant is not None
            and request.tenant.is_suspended
            and request.path not in EXCLUDED_FROM_SUSPENSION_CHECK
        ):
            return JsonResponse(
                {
                    "success": False,
                    "error_type": "tenant_suspended",
                    "message": "This workspace has been suspended.",
                },
                status=403,
            )

        request.tenant_membership = None
        auth_user = None

        if request.tenant is not None:
            try:
                jwt_auth = JWTAuthentication()
                result = jwt_auth.authenticate(request)
                if result is not None:
                    auth_user, _ = result
            except Exception:
                pass

        # Skip membership enforcement for token/auth endpoints
        if request.path in SKIP_MEMBERSHIP_CHECK_PATHS:
            return self.get_response(request)

        if auth_user is not None and not auth_user.is_superuser:
            membership = TenantMembership.objects.filter(
                user=auth_user,
                tenant=request.tenant,
                is_active=True,
            ).first()

            if membership is None:
                return JsonResponse(
                    {
                        "success": False,
                        "message": "You do not have access to this workspace.",
                    },
                    status=403,
                )

            request.tenant_membership = membership

        return self.get_response(request)
