"""Browser-origin checks for API endpoints that issue or consume auth cookies."""

import re
from urllib.parse import urlsplit

from django.conf import settings
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission, SAFE_METHODS


def _request_origin(value, *, referer=False):
    if not value or value == "null" or any(ord(char) < 33 or ord(char) == 127 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        parsed.port  # Reject malformed ports before matching configured origins.
    except (TypeError, ValueError):
        return None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname or parsed.username or parsed.password
        or (not referer and (parsed.path or parsed.query or parsed.fragment))
        or (referer and parsed.scheme != "https")
    ):
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def _trusted(origin):
    if origin is None:
        return False
    if origin in settings.CORS_ALLOWED_ORIGINS:
        return True
    return any(re.fullmatch(pattern, origin) for pattern in settings.CORS_ALLOWED_ORIGIN_REGEXES)


class TrustedFrontendOrigin(BasePermission):
    """Protect cookie actions without requiring a JavaScript-readable CSRF cookie.

    Browser Origin is authoritative, including an explicit opaque/null Origin.
    A missing Origin can use a trusted HTTPS Referer. Cookie-free non-browser
    callers may omit both; browser fetch metadata cannot bypass this check.
    Bearer-token API views retain their existing authentication policy.
    """

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        if "Origin" in request.headers:
            allowed = _trusted(_request_origin(request.headers["Origin"]))
        elif "Referer" in request.headers:
            allowed = _trusted(_request_origin(request.headers["Referer"], referer=True))
        else:
            allowed = not request.COOKIES and not request.headers.get("Sec-Fetch-Site")
        if not allowed:
            # A 403 avoids treating a rejected browser origin as an expired JWT.
            raise PermissionDenied("Request origin is not allowed.")
        return True
