#!/usr/bin/env python3
"""Create config.env for a local restaurant install with fresh secrets.

The installer calls this once on a fresh machine. It never overwrites an
existing config.env, and it never prints generated values.

Usage (from the repository root):
    python3 back/scripts/generate_local_config.py \
        --template config.env.local.example --output config.env
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

# key -> token_urlsafe entropy in bytes
SECRET_KEYS = {
    "SECRET_KEY": 48,
    "REFRESH_SECRET_KEY": 48,
    "POSTGRES_PASSWORD": 32,
}


def apply_secrets(text: str, values: dict[str, str]) -> str:
    """Replace KEY= lines for keys in `values`, append missing keys."""
    seen: set[str] = set()
    lines: list[str] = []
    for line in text.splitlines():
        key = line.partition("=")[0].strip()
        if key in values:
            lines.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            lines.append(line)
    for key in sorted(values.keys() - seen):
        lines.append(f"{key}={values[key]}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", default="config.env.local.example")
    parser.add_argument("--output", default="config.env")
    args = parser.parse_args(argv)

    output = Path(args.output)
    if output.exists():
        print(f"ERROR: {output} already exists; refusing to overwrite.", file=sys.stderr)
        return 1

    template = Path(args.template)
    if not template.is_file():
        print(f"ERROR: template not found: {template}", file=sys.stderr)
        return 1

    values = {key: secrets.token_urlsafe(size) for key, size in SECRET_KEYS.items()}
    output.write_text(
        apply_secrets(template.read_text(encoding="utf-8"), values),
        encoding="utf-8",
    )
    output.chmod(0o600)
    print(f"Wrote {output} (mode 600) with generated: {', '.join(sorted(values))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
