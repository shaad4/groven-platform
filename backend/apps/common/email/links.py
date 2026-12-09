"""Build email links from deployment settings rather than a production hostname."""

import hashlib
import json
import re
from urllib.parse import urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def frontend_url(path="", *, tenant_slug=None, query=None):
    base = urlsplit(settings.FRONTEND_URL)
    if base.scheme not in {"http", "https"} or not base.hostname or base.username or base.password:
        raise ImproperlyConfigured("FRONTEND_URL must be an HTTP(S) URL without credentials.")
    if base.query or base.fragment or base.path.rstrip("/"):
        raise ImproperlyConfigured("FRONTEND_URL must be an origin without a path, query, or fragment.")
    hostname = base.hostname
    if tenant_slug:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", str(tenant_slug)):
            raise ValueError("Invalid workspace slug for email URL.")
        hostname = f"{tenant_slug}.{hostname}"
    elif ":" in hostname:
        hostname = f"[{hostname}]"
    netloc = f"{hostname}:{base.port}" if base.port else hostname
    return urlunsplit((base.scheme, netloc, "/" + path.lstrip("/"), urlencode(query or {}), ""))


def email_key(event, *identifiers):
    """Keep reset/invite tokens and addresses out of provider idempotency headers."""
    value = json.dumps([event, *map(str, identifiers)], separators=(",", ":"))
    return "transactional/" + hashlib.sha256(value.encode("utf-8")).hexdigest()
