"""Validation shared by deployment tools. No shell evaluation of configuration."""

import ast
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


class ConfigurationError(ValueError):
    pass


def required(values, name):
    value = values.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"{name} is required")
    if "\n" in value or "\r" in value or "\x00" in value:
        raise ConfigurationError(f"{name} must be a single line")
    return value


def hostname(value):
    if len(value) > 253 or value != value.lower() or "." not in value:
        raise ConfigurationError("Use a fully qualified lowercase DNS hostname")
    if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p)
           for p in value.split(".")):
        raise ConfigurationError("Invalid DNS hostname")
    return value


def domain_settings(values):
    domain = hostname(required(values, "APP_DOMAIN"))
    api = hostname(required(values, "API_HOSTNAME"))
    if not api.endswith("." + domain) or api.count(".") != domain.count(".") + 1:
        raise ConfigurationError("API_HOSTNAME must be a direct subdomain of APP_DOMAIN")
    origin = required(values, "FRONTEND_URL").rstrip("/")
    parts = urlsplit(origin)
    if parts.scheme != "https" or parts.netloc != domain or parts.path or parts.query or parts.fragment:
        raise ConfigurationError("FRONTEND_URL must be the HTTPS APP_DOMAIN origin")
    return domain, api, origin


def image_reference(value, *, require_registry=False):
    if not re.fullmatch(r"(?:[a-z0-9][a-z0-9./:_-]*@)?sha256:[a-f0-9]{64}", value):
        raise ConfigurationError("Images must use an immutable sha256 digest or local image ID")
    if require_registry and "@" not in value:
        raise ConfigurationError("A pullable registry image with @sha256 digest is required")
    return value


def revision(value):
    if not re.fullmatch(r"[a-f0-9]{40}", value):
        raise ConfigurationError("A full lowercase 40-character Git revision is required")
    return value


def absolute_path(value, name):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or len(path.parts) < 3:
        raise ConfigurationError(f"{name} must be a specific absolute path without '..'")
    return path.resolve()


def read_env(path):
    """Read a small literal dotenv file; never source it or expand $variables."""
    values = {}
    for number, raw in enumerate(Path(path).read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ConfigurationError(f"Invalid configuration assignment on line {number}")
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or key in values:
            raise ConfigurationError(f"Invalid or repeated configuration key on line {number}")
        if value.startswith(("'", '"')):
            try:
                value = ast.literal_eval(value)
            except (ValueError, SyntaxError) as exc:
                raise ConfigurationError(f"Invalid quoted value on line {number}") from exc
            if not isinstance(value, str):
                raise ConfigurationError(f"Expected text on line {number}")
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        if "$" in value or "`" in value or "\n" in value or "\x00" in value:
            raise ConfigurationError(f"Use a literal value on line {number}")
        values[key] = value
    return values


def deployment_config(path):
    values = read_env(path)
    domain_settings(values)
    for key in ("DEPLOY_ROOT", "APP_ENV_FILE"):
        values[key] = str(absolute_path(required(values, key), key))
    if values.get("LEGACY_FRONTEND_DIR"):
        values["LEGACY_FRONTEND_DIR"] = str(absolute_path(values["LEGACY_FRONTEND_DIR"], "LEGACY_FRONTEND_DIR"))
    values["ORIGIN_FRONTEND_MODE"] = values.get("ORIGIN_FRONTEND_MODE", "legacy")
    if values["ORIGIN_FRONTEND_MODE"] not in {"legacy", "api-only"}:
        raise ConfigurationError("ORIGIN_FRONTEND_MODE must be legacy or api-only")
    if values["ORIGIN_FRONTEND_MODE"] == "legacy" and not values.get("LEGACY_FRONTEND_DIR"):
        raise ConfigurationError("Preserve LEGACY_FRONTEND_DIR before the backend-first cutover, or explicitly select api-only after edge cutover")
    if values["ORIGIN_FRONTEND_MODE"] == "api-only" and values.get("LEGACY_FRONTEND_DIR"):
        raise ConfigurationError("Remove LEGACY_FRONTEND_DIR when selecting api-only")
    for key in ("COMPOSE_PROJECT_NAME", "POSTGRES_VOLUME_NAME", "REDIS_VOLUME_NAME",
                "STATIC_VOLUME_NAME", "BEAT_VOLUME_NAME"):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", required(values, key)):
            raise ConfigurationError(f"Invalid {key}")
    for key in ("POSTGRES_IMAGE", "REDIS_IMAGE", "NGINX_IMAGE"):
        image_reference(required(values, key), require_registry=key == "NGINX_IMAGE")
    for key, default, maximum in (("API_LISTEN_PORT", "", 65535), ("WEB_CONCURRENCY", "2", 64),
                                  ("CELERY_CONCURRENCY", "2", 64)):
        value = values.get(key, default)
        if not value.isdigit() or not 1 <= int(value) <= maximum:
            raise ConfigurationError(f"Invalid {key}")
        values[key] = value
    values["ENABLE_BEAT"] = values.get("ENABLE_BEAT", "true")
    if values["ENABLE_BEAT"] not in {"true", "false"}:
        raise ConfigurationError("ENABLE_BEAT must be true or false")
    forbidden = {"SECRET_KEY", "DB_PASSWORD", "INSTABOX_API_KEY", "CLOUDFLARE_API_TOKEN"}
    if forbidden & values.keys():
        raise ConfigurationError("Keep application/transport secrets out of the deployment configuration")
    return values


def read_manifest(path):
    manifest = json.loads(Path(path).read_text())
    if manifest.get("schema_version") != 1:
        raise ConfigurationError("Unsupported release manifest schema")
    revision(manifest.get("revision", ""))
    image_reference(manifest.get("backend_image", ""), require_registry=True)
    hostname(manifest.get("app_domain", ""))
    return manifest


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
