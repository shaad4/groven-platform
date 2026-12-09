#!/usr/bin/env python3
"""Capture a prepared public origin artifact for the first edge release."""

import argparse
import os
from pathlib import Path

from common import absolute_path, required
from transport import cli_run


CHECK = """from pathlib import Path
import sys
p = Path(sys.argv[1])
if not (p / 'index.html').is_file() or (p / 'index.html').is_symlink():
    raise SystemExit('Expected a regular public index.html')
if not (p / 'assets').is_dir() or (p / 'assets').is_symlink() or p.is_symlink():
    raise SystemExit('Expected a regular public artifact directory')
for f in p.rglob('*'):
    name = f.name.lower()
    if (f.is_symlink() or name.startswith(('.env', '.git')) or name.endswith('.env')
            or '.env.' in name or f.suffix.lower() in {'.pem', '.key', '.p12', '.pfx'}):
        raise SystemExit('Public artifact contains a symlink, environment file, or private key')
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    required(os.environ, "INSTABOX_API_KEY")
    machine = required(os.environ, "INSTABOX_MACHINE")
    source = absolute_path(required(os.environ, "LEGACY_FRONTEND_DIR"), "LEGACY_FRONTEND_DIR")
    cli = Path(__file__).resolve().parents[1] / "tools/node_modules/.bin/instabox"
    if args.destination.exists():
        raise ValueError("Previous frontend destination must be a new directory")
    cli_run(cli, ["exec", machine, "--", "python3", "-c", CHECK, str(source)])
    args.destination.mkdir(parents=True)
    cli_run(cli, ["pull", machine, str(source) + "/", str(args.destination)])


if __name__ == "__main__":
    main()
