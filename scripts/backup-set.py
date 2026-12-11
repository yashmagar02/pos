#!/usr/bin/env python3
"""Host CLI for the canonical complete-backup-set rule (M10.1.2).

Exit 0 only when the payload, payload checksum, encrypted config, config
checksum and external manifest are all present and consistent. No decryption,
no private key.

Usage: ./scripts/backup-set.py verify <archive>
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "back"))

from app.backup_set import verify_set  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "verify":
        print("usage: backup-set.py verify <archive>", file=sys.stderr)
        return 2

    archive = Path(argv[1])
    result = verify_set(archive)
    if not result.complete:
        print(f"ERROR: {archive.name}: {result.reason}", file=sys.stderr)
        return 1

    print(f"OK  complete set: {archive.name}")
    print("OK  sidecar describes this archive")
    print(f"OK  payload sha256 {result.payload_sha256}")
    print(f"OK  config sha256 {result.config_sha256}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
