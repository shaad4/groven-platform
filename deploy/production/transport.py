#!/usr/bin/env python3
"""Send a deterministic release bundle through the pinned official Instabox CLI."""

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

from common import ConfigurationError, absolute_path, hostname, image_reference, required, revision


BUNDLE_FILES = ("common.py", "release.py", "compose.yml", "compose.legacy.yml", "nginx.conf")

# This program receives exact argv and binary stdin; no interpolated shell program.
UNPACK = r'''
import hashlib, io, os, pathlib, shutil, sys, tarfile, tempfile
os.umask(0o077)
root, release, expected = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
data = sys.stdin.buffer.read(2 * 1024 * 1024 + 1)
if len(data) > 2 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != expected:
    raise SystemExit("Invalid release bundle length or checksum")
releases = root / "releases"
releases.mkdir(parents=True, exist_ok=True)
destination = releases / release
if destination.exists():
    if (destination / ".bundle.sha256").read_text().strip() != expected:
        raise SystemExit("This revision already has a different immutable release bundle")
    raise SystemExit(0)
temporary = pathlib.Path(tempfile.mkdtemp(prefix=".incoming-", dir=releases))
allowed = {"common.py", "release.py", "compose.yml", "compose.legacy.yml", "nginx.conf", "manifest.json"}
try:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = archive.getmembers()
        if len(members) != len(allowed) or {m.name for m in members} != allowed:
            raise ValueError("Unexpected release bundle members")
        if any(not m.isfile() or m.size > 1024 * 1024 for m in members):
            raise ValueError("Invalid release bundle entry")
        for member in members:
            with archive.extractfile(member) as source:
                (temporary / member.name).write_bytes(source.read())
    (temporary / ".bundle.sha256").write_text(expected + "\n")
    temporary.rename(destination)
finally:
    if temporary.exists():
        shutil.rmtree(temporary)
'''


def make_bundle(directory, manifest):
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            contents = {name: (Path(directory) / name).read_bytes() for name in BUNDLE_FILES}
            contents["manifest.json"] = (json.dumps(manifest, sort_keys=True) + "\n").encode()
            for name in sorted(contents):
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = len(contents[name]), 0o600, 0
                archive.addfile(info, io.BytesIO(contents[name]))
    return output.getvalue()


def cli_run(cli, arguments, *, stdin=subprocess.DEVNULL, capture=False, check=True):
    result = subprocess.run([str(cli), *arguments], stdin=stdin,
                            stdout=subprocess.PIPE if capture else None,
                            text=capture, check=False)
    if check and result.returncode:
        raise RuntimeError(f"Instabox CLI exited with status {result.returncode}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--cli", type=Path,
                        default=Path(__file__).resolve().parents[1] / "tools/node_modules/.bin/instabox")
    args = parser.parse_args()
    manifest = {"schema_version": 1, "revision": revision(args.revision),
                "backend_image": image_reference(args.image, require_registry=True),
                "app_domain": hostname(required(os.environ, "APP_DOMAIN"))}
    root = absolute_path(required(os.environ, "DEPLOY_ROOT"), "DEPLOY_ROOT")
    config = absolute_path(required(os.environ, "DEPLOY_CONFIG_FILE"), "DEPLOY_CONFIG_FILE")
    machine = required(os.environ, "INSTABOX_MACHINE")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", machine):
        raise ConfigurationError("Invalid INSTABOX_MACHINE name or ID")
    bundle = make_bundle(Path(__file__).resolve().parent, manifest)
    checksum = hashlib.sha256(bundle).hexdigest()
    if args.dry_run:
        print(json.dumps({"manifest": manifest, "bundle_sha256": checksum,
                          "release_directory": str(root / "releases" / manifest["revision"]),
                          "config_file": str(config)}, indent=2))
        return
    required(os.environ, "INSTABOX_API_KEY")
    if not args.cli.is_file():
        raise ConfigurationError("Install the locked deployment tools with npm ci first")
    with tempfile.TemporaryFile() as source:
        source.write(bundle)
        source.seek(0)
        cli_run(args.cli, ["exec", machine, "--stdin", "--timeout", "600", "--", "python3", "-c", UNPACK,
                           str(root), manifest["revision"], checksum], stdin=source)
    script = root / "releases" / manifest["revision"] / "release.py"
    result = cli_run(args.cli, ["exec", machine, "--background", "--json", "--",
                               "python3", str(script), "apply", "--config", str(config)], capture=True)
    job = json.loads(result.stdout).get("jobId", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", job):
        raise RuntimeError("Instabox did not return a valid background job ID")
    print(f"Instabox deployment job: {job}", flush=True)
    result = cli_run(args.cli, ["jobs", "wait", machine, job, "--timeout", "30m"], check=False)
    cli_run(args.cli, ["jobs", "logs", machine, job], check=False)
    if result.returncode:
        raise RuntimeError(f"Deployment job did not complete successfully (status {result.returncode}). "
                           f"A timed-out CI wait does not stop job {job}; check it before retrying.")


if __name__ == "__main__":
    try:
        main()
    except (ConfigurationError, RuntimeError, OSError, ValueError) as error:
        print(f"Deployment transport stopped: {error}", file=sys.stderr)
        sys.exit(1)
