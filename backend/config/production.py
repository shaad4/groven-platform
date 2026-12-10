"""Environment-driven production settings for the Instabox container stack."""

import re
from urllib.parse import urlsplit

from decouple import config
from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F403


def _require(*names):
    missing = [name for name in names if not globals().get(name)]
    if missing:
        raise ImproperlyConfigured("Missing production settings: " + ", ".join(missing))


_require("SECRET_KEY", "APP_DOMAIN", "FRONTEND_URL", "API_HOSTNAME", "DEFAULT_FROM_EMAIL")
if DEBUG:
    raise ImproperlyConfigured("DEBUG must be False in production.")
if len(SECRET_KEY) < 32 or SECRET_KEY.startswith("django-insecure-"):
    raise ImproperlyConfigured("Production requires a strong, stable SECRET_KEY.")
if "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured("ALLOWED_HOSTS must identify this deployment's hosts.")
if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", APP_DOMAIN):
    raise ImproperlyConfigured("APP_DOMAIN must be a hostname without a scheme, port or wildcard.")
_origin = urlsplit(FRONTEND_URL)
if (
    _origin.scheme != "https"
    or _origin.hostname != APP_DOMAIN
    or _origin.path not in ("", "/")
    or _origin.query or _origin.fragment or _origin.username or _origin.password
):
    raise ImproperlyConfigured("FRONTEND_URL must be the HTTPS origin of APP_DOMAIN.")
if AUTH_COOKIE_SAMESITE not in ("Lax", "Strict", "None") or not AUTH_COOKIE_SECURE:
    raise ImproperlyConfigured("Production authentication cookies must be secure with a valid SameSite policy.")
if COOKIE_DOMAIN and COOKIE_DOMAIN.lstrip(".") != APP_DOMAIN:
    raise ImproperlyConfigured("COOKIE_DOMAIN must be empty (host-only) or match APP_DOMAIN.")
if EMAIL_BACKEND == "apps.common.email.backends.ResendEmailBackend":
    _require("RESEND_API_KEY")
    if urlsplit(RESEND_API_URL).scheme != "https":
        raise ImproperlyConfigured("RESEND_API_URL must use HTTPS.")

_require("STORAGE_PRIVATE_BUCKET", "STORAGE_PUBLIC_BUCKET", "STORAGE_PUBLIC_BASE_URL")
if STORAGE_PRIVATE_BUCKET == STORAGE_PUBLIC_BUCKET:
    raise ImproperlyConfigured("Private request files and public branding require separate storage buckets.")
if STORAGE_PROVIDER not in ("supabase", "s3"):
    raise ImproperlyConfigured("STORAGE_PROVIDER must be supabase or s3.")
if bool(LEGACY_STORAGE_PROVIDER) != bool(LEGACY_STORAGE_BUCKET):
    raise ImproperlyConfigured("Set both LEGACY_STORAGE_PROVIDER and LEGACY_STORAGE_BUCKET after inventorying existing files.")
if LEGACY_STORAGE_PROVIDER and LEGACY_STORAGE_PROVIDER not in ("supabase", "s3"):
    raise ImproperlyConfigured("LEGACY_STORAGE_PROVIDER must be supabase or s3.")
if "supabase" in (STORAGE_PROVIDER, LEGACY_STORAGE_PROVIDER):
    _require("SUPABASE_S3_ENDPOINT_URL", "SUPABASE_S3_REGION", "SUPABASE_S3_ACCESS_KEY_ID", "SUPABASE_S3_SECRET_ACCESS_KEY")
    if urlsplit(SUPABASE_S3_ENDPOINT_URL).scheme != "https":
        raise ImproperlyConfigured("SUPABASE_S3_ENDPOINT_URL must use HTTPS.")
if "s3" in (STORAGE_PROVIDER, LEGACY_STORAGE_PROVIDER):
    _require("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_S3_REGION_NAME")
if urlsplit(STORAGE_PUBLIC_BASE_URL).scheme != "https":
    raise ImproperlyConfigured("STORAGE_PUBLIC_BASE_URL must use HTTPS.")
if not 0 < STORAGE_UPLOAD_TTL <= STORAGE_CONFIRM_TTL <= 86400:
    raise ImproperlyConfigured("Storage confirmation must outlive upload signing and expire within one day.")
if STORAGE_MAX_FILE_SIZE_BYTES <= 0 or not 0 < STORAGE_DOWNLOAD_TTL <= 86400:
    raise ImproperlyConfigured("Storage size and download expiry must be positive and bounded.")

# Nginx is the only caller of the app ports and supplies the trusted proxy header.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = config("SECURE_SSL_REDIRECT", default=True, cast=bool)
SECURE_REDIRECT_EXEMPT = [r"^api/health/$"]
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = config("SECURE_HSTS_SECONDS", default=3600, cast=int)
SECURE_HSTS_INCLUDE_SUBDOMAINS = config("SECURE_HSTS_INCLUDE_SUBDOMAINS", default=False, cast=bool)
SECURE_HSTS_PRELOAD = False
SECURE_CONTENT_TYPE_NOSNIFF = True
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
DATABASES["default"]["OPTIONS"] = {"connect_timeout": 5}

# Container logs belong on stdout; Docker controls their retention.
LOGGING["handlers"] = {"console": LOGGING["handlers"]["console"]}
LOGGING["root"]["handlers"] = ["console"]
for _logger in LOGGING["loggers"].values():
    _logger["handlers"] = ["console"]
