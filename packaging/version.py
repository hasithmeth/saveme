#!/usr/bin/env python3
"""Read the package version without importing the package.

Importing `saveme` here would pull in pydantic and yt-dlp for one string, and
would make the version check fail for reasons that have nothing to do with the
version. Stdlib only, so this runs before `uv sync`.
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
INIT = ROOT / "src" / "saveme" / "__init__.py"

_PATTERN = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.MULTILINE)


def read_version() -> str:
    match = _PATTERN.search(INIT.read_text(encoding="utf-8"))
    if not match:
        sys.exit(f"no __version__ literal found in {INIT}")
    return match.group(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-tag", help="git tag that must equal v<version>")
    parser.add_argument(
        "--github-output",
        action="store_true",
        help="print as version=<v> for $GITHUB_OUTPUT",
    )
    args = parser.parse_args(argv)

    version = read_version()

    if args.check_tag:
        expected = f"v{version}"
        if args.check_tag != expected:
            sys.exit(
                f"tag {args.check_tag} does not match {expected} from "
                f"src/saveme/__init__.py.\n"
                "Bump __version__ and commit, or delete the tag and retag."
            )
        print(f"tag {args.check_tag} matches the package version", file=sys.stderr)

    print(f"version={version}" if args.github_output else version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
