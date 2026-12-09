#!/usr/bin/env python3
"""VM-side releases. Reuses verified infrastructure; never deletes data volumes."""

import argparse
import contextlib
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.request

from common import ConfigurationError, atomic_json, deployment_config, read_manifest, revision


def run(command, *, env=None, capture=False, stdin=None, stdout=None):
    result = subprocess.run(command, env=env, stdin=stdin,
                            stdout=subprocess.PIPE if capture else stdout, text=capture,
                            check=False)
    if result.returncode:
        raise RuntimeError(f"{command[0]} failed with exit status {result.returncode}")
    return result.stdout.strip() if capture else None


class Release:
    def __init__(self, directory, config_path):
        self.directory = Path(directory).resolve()
        self.config_path = Path(config_path).resolve()
        self.config = deployment_config(self.config_path)
        self.manifest = read_manifest(self.directory / "manifest.json")
        if self.manifest["app_domain"] != self.config["APP_DOMAIN"]:
            raise ConfigurationError("The release domain does not match the VM configuration")
        self.root = Path(self.config["DEPLOY_ROOT"])
        if self.directory != self.root / "releases" / self.manifest["revision"]:
            raise ConfigurationError("Release is outside its configured immutable release directory")
        self.env = os.environ.copy()
        for name in ("DB_NAME", "DB_USER", "DB_PASSWORD"):
            self.env.pop(name, None)  # The private VM file is authoritative.
        self.env.update(self.config)
        self.env["BACKEND_IMAGE"] = self.manifest["backend_image"]
        self.compose = ["docker", "compose", "--project-name", self.config["COMPOSE_PROJECT_NAME"],
                        "--env-file", self.config["APP_ENV_FILE"], "--env-file", str(self.config_path),
                        "-f", str(self.directory / "compose.yml")]
        if self.config.get("LEGACY_FRONTEND_DIR"):
            self.compose += ["-f", str(self.directory / "compose.legacy.yml")]

    def dc(self, *arguments, **kwargs):
        return run(self.compose + list(arguments), env=self.env, **kwargs)

    def inspect(self, container, expression):
        return run(["docker", "inspect", "--format", expression, container], capture=True)

    def service(self, name):
        containers = self.dc("ps", "--all", "--quiet", name, capture=True).splitlines()
        if len(containers) != 1:
            raise RuntimeError(f"Expected exactly one existing {name} container")
        return containers[0]

    def preflight(self):
        app_env = Path(self.config["APP_ENV_FILE"])
        if not app_env.is_file() or app_env.stat().st_mode & 0o077:
            raise ConfigurationError("APP_ENV_FILE must exist and be readable only by its owner (0600)")
        if self.config.get("LEGACY_FRONTEND_DIR"):
            if not (Path(self.config["LEGACY_FRONTEND_DIR"]) / "index.html").is_file():
                raise ConfigurationError("The preserved frontend directory must contain index.html")
        version_text = run(["docker", "compose", "version", "--short"], capture=True).lstrip("v")
        try:
            parts = tuple(int(x) for x in version_text.split("-")[0].split(".")[:2])
        except ValueError as exc:
            raise RuntimeError("Cannot identify the Docker Compose version") from exc
        if parts < (2, 24):
            raise RuntimeError("Docker Compose 2.24 or later is required")
        self.dc("config", "--quiet")  # Never print expanded configuration or secrets.
        for key in ("POSTGRES_VOLUME_NAME", "REDIS_VOLUME_NAME", "STATIC_VOLUME_NAME", "BEAT_VOLUME_NAME"):
            run(["docker", "volume", "inspect", "--format", "{{.Name}}", self.config[key]], capture=True)
        for service, image_key, volume_key in (
            ("postgres", "POSTGRES_IMAGE", "POSTGRES_VOLUME_NAME"),
            ("redis", "REDIS_IMAGE", "REDIS_VOLUME_NAME"),
        ):
            container = self.service(service)
            if self.inspect(container, "{{.State.Running}}") != "true":
                raise RuntimeError(f"Existing {service} must be running; this command does not bootstrap infrastructure")
            expected_id = run(["docker", "image", "inspect", "--format", "{{.Id}}", self.config[image_key]], capture=True)
            if self.inspect(container, "{{.Image}}") != expected_id:
                raise RuntimeError(f"{image_key} must identify the currently running image; upgrade infrastructure separately")
            mounts = json.loads(self.inspect(container, "{{json .Mounts}}"))
            if not any(m.get("Name") == self.config[volume_key] for m in mounts):
                raise RuntimeError(f"{volume_key} is not mounted in the existing {service} container")
            users = run(["docker", "ps", "--no-trunc", "--filter", f"volume={self.config[volume_key]}",
                         "--format", "{{.ID}}"], capture=True).splitlines()
            if service == "postgres" and users != [container]:
                raise RuntimeError("The PostgreSQL volume is also attached to another running container")
        # Verify an existing PostgreSQL 16 cluster, without starting another database.
        self.dc("exec", "-T", "postgres", "sh", "-ec", 'test "$(cat "$PGDATA/PG_VERSION")" = 16')
        self.dc("exec", "-T", "postgres", "sh", "-ec", 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"')
        self.dc("exec", "-T", "redis", "redis-cli", "ping")
        self.dc("pull", "backend", "daphne", "worker", "beat", "nginx")
        image_revision = run(["docker", "image", "inspect", "--format",
                              '{{index .Config.Labels "org.opencontainers.image.revision"}}',
                              self.manifest["backend_image"]], capture=True)
        if image_revision != self.manifest["revision"]:
            raise RuntimeError("The backend image revision label does not match this release")

    def backup(self):
        backup_dir = self.root / "backups"
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path = backup_dir / f"{stamp}-{self.manifest['revision']}.dump"
        temporary = path.with_suffix(".partial")
        try:
            with temporary.open("xb") as destination:
                self.dc("exec", "-T", "postgres", "sh", "-ec",
                        'pg_dump --format=custom --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"',
                        stdout=destination)
            if not temporary.stat().st_size:
                raise RuntimeError("Database backup was empty")
            with temporary.open("rb") as source:
                self.dc("exec", "-T", "postgres", "pg_restore", "--list", stdin=source,
                        stdout=subprocess.DEVNULL)
            temporary.rename(path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        print(f"Database dump created and archive checked: {path}", flush=True)
        print("A pg_restore listing is not a restore rehearsal; retain an off-VM copy.", flush=True)
        return str(path)

    def services(self):
        # Keep the old scheduler stopped while the shared application image changes.
        self.dc("stop", "beat")
        self.dc("run", "--rm", "--no-deps", "--user", "0", "backend", "sh", "-ec",
                "mkdir -p /app/staticfiles && chown 10001:10001 /app/staticfiles")
        self.dc("run", "--rm", "--no-deps", "--user", "0", "beat", "sh", "-ec",
                "mkdir -p /app/state && chown 10001:10001 /app/state")
        self.dc("run", "--rm", "--no-deps", "--user", "0", "backend", "python", "manage.py",
                "collectstatic", "--noinput")
        self.dc("up", "-d", "--no-deps", "--wait", "--wait-timeout", "180", "backend", "daphne", "worker", "nginx")
        if self.config.get("ENABLE_BEAT", "true") == "true":
            self.dc("up", "-d", "--no-deps", "beat")
            if self.inspect(self.service("beat"), "{{.State.Running}}") != "true":
                raise RuntimeError("The scheduler did not start")
        # This endpoint proxies to Django's database/cache readiness view.
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.config['API_LISTEN_PORT']}/healthz",
            headers={"Host": self.config["API_HOSTNAME"], "X-Forwarded-Proto": "https"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            if response.status != 200:
                raise RuntimeError("The API gateway readiness probe failed")
            if json.load(response).get("status") != "ok":
                raise RuntimeError("The gateway did not return Django's readiness status")

    def apply(self, *, rollback=False):
        self.preflight()
        backup = self.backup()
        self.dc("run", "--rm", "--no-deps", "backend", "python", "manage.py", "check", "--deploy", "--fail-level", "ERROR")
        if not rollback:
            self.dc("run", "--rm", "--no-deps", "backend", "python", "manage.py", "migrate", "--plan")
            self.dc("run", "--rm", "--no-deps", "backend", "python", "manage.py", "migrate", "--noinput")
            self.dc("run", "--rm", "--no-deps", "backend", "python", "manage.py", "check_storage_migration")
        self.services()
        state_path = self.root / "current.json"
        if state_path.exists():
            atomic_json(self.root / "previous.json", json.loads(state_path.read_text()))
        state = {**self.manifest, "directory": str(self.directory), "backup": backup,
                 "deployed_at": datetime.now(timezone.utc).isoformat(),
                 "app_environment_sha256": hashlib.sha256(Path(self.config["APP_ENV_FILE"]).read_bytes()).hexdigest(),
                 "rollback": rollback}
        atomic_json(self.directory / "successful.json", state)
        atomic_json(state_path, state)
        print(f"Release {self.manifest['revision']} is ready through the API gateway.", flush=True)


@contextlib.contextmanager
def deployment_lock(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "deployment.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another deployment or backup is running") from exc
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "apply", "backup", "rollback"))
    parser.add_argument("--config", required=True, help="Absolute VM deployment environment file")
    parser.add_argument("--release", help="Previously successful Git revision, for rollback")
    parser.add_argument("--schema-compatible", action="store_true", help="Operator has verified the old release works with the current schema")
    parser.add_argument("--environment-reviewed", action="store_true", help="Operator reviewed changed application secrets/settings for rollback")
    args = parser.parse_args()
    os.umask(0o077)
    configuration = deployment_config(args.config)
    if args.command == "validate":
        print("Deployment configuration is valid; no server commands were executed.")
        return
    directory = Path(__file__).resolve().parent
    if args.command == "rollback":
        if not args.release or not args.schema_compatible:
            raise ConfigurationError("Rollback requires --release and --schema-compatible; it never restores a database")
        directory = Path(configuration["DEPLOY_ROOT"]) / "releases" / revision(args.release)
        success = directory / "successful.json"
        if not success.is_file():
            raise ConfigurationError("Rollback target has no successful deployment record")
        old = json.loads(success.read_text())
        fingerprint = hashlib.sha256(Path(configuration["APP_ENV_FILE"]).read_bytes()).hexdigest()
        if fingerprint != old.get("app_environment_sha256") and not args.environment_reviewed:
            raise ConfigurationError("Application environment changed; review it and use --environment-reviewed")
    release = Release(directory, args.config)
    with deployment_lock(release.root):
        if args.command == "backup":
            release.preflight()
            release.backup()
        else:
            release.apply(rollback=args.command == "rollback")


if __name__ == "__main__":
    try:
        main()
    except (ConfigurationError, RuntimeError, OSError, ValueError) as error:
        print(f"Deployment stopped: {error}", file=sys.stderr)
        print("Existing database volumes are retained. Inspect the state before retrying; a failed release can leave some application services updated.", file=sys.stderr)
        sys.exit(1)
