"""Tenant labels are scoped to the configured deployment domain."""

import re
from urllib.parse import urlsplit

from django.conf import settings


def valid_tenant_slug(slug):
    return bool(
        isinstance(slug, str)
        and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", slug)
        and slug not in settings.TENANT_RESERVED_SUBDOMAINS
    )


def tenant_slug_for_host(host):
    try:
        hostname = (urlsplit(f"//{host}").hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    root = settings.APP_DOMAIN.lower().rstrip(".")
    suffix = f".{root}"
    if not root or not hostname.endswith(suffix):
        return None
    slug = hostname[:-len(suffix)]
    return slug if valid_tenant_slug(slug) else None
