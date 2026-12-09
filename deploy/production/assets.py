#!/usr/bin/env python3
"""Add previous immutable Vite assets without replacing the candidate HTML."""

import argparse
from pathlib import Path
import shutil


def preserve_assets(previous, candidate):
    source = Path(previous).resolve() / "assets"
    destination = Path(candidate).resolve() / "assets"
    if not source.is_dir() or not (Path(previous) / "index.html").is_file():
        raise ValueError("Previous frontend artifact must contain index.html and assets/")
    if not (Path(candidate) / "index.html").is_file():
        raise ValueError("Candidate frontend artifact must contain index.html")
    for path in source.rglob("*"):
        if path.is_symlink():
            raise ValueError("Frontend artifacts must not contain symlinks")
        if path.is_file():
            target = destination / path.relative_to(source)
            if target.exists():
                if target.read_bytes() != path.read_bytes():
                    raise ValueError("A supposedly immutable asset path has different contents")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--rollback-output", type=Path)
    args = parser.parse_args()
    preserve_assets(args.previous, args.candidate)
    if args.rollback_output:
        if args.rollback_output.exists():
            raise ValueError("Rollback output must be a new directory")
        shutil.copytree(args.previous, args.rollback_output)
        preserve_assets(args.candidate, args.rollback_output)


if __name__ == "__main__":
    main()
