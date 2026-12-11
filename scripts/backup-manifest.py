#!/usr/bin/env python3
"""Manifest helper for M10 backups. Stdlib only; no jq on the target hosts.

Subcommands
  field    FILE FIELD            print a dotted field (e.g. payload.sha256)
  validate FILE --kind K         exit non-zero unless K's required keys exist
  sidecar  --internal F --out G  build the external sidecar from the internal manifest
           --payload-file/--payload-sha256/--payload-plain-sha256/--payload-bytes
           --config-file/--config-sha256/--config-plain-sha256/--config-bytes
           --encryption age|gpg
  compare  --internal F --sidecar G   exit non-zero if the two disagree
  pair     --out F key=value...  write a flat JSON object (integers for digits)

Design: the archive's own checksum never lives inside the archive it hashes.
The internal MANIFEST.json describes the payload contents; the external
<base>.manifest.json holds the encrypted + plain hashes of payload and config.
"""

from __future__ import annotations

import argparse
import json
import sys

INTERNAL_REQUIRED = (
    "backup_version",
    "created_at",
    "hostname",
    "commit",
    "schema_version",
    "pg_dump_format",
    "payload_members",
    "uploads",
    "counts",
)
SIDECAR_REQUIRED = (
    "backup_version",
    "created_at",
    "hostname",
    "commit",
    "schema_version",
    "counts",
    "payload",
    "config",
)


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def load(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        fail(f"cannot read {path}: {exc}")
    except json.JSONDecodeError as exc:
        fail(f"{path} is not valid JSON: {exc}")
    if not isinstance(data, dict):
        fail(f"{path} is not a JSON object")
    return data


def dotted(data: dict, path: str):
    node = data
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            fail(f"missing field {path}")
        node = node[part]
    return node


def validate(data: dict, kind: str) -> None:
    required = INTERNAL_REQUIRED if kind == "internal" else SIDECAR_REQUIRED
    missing = [key for key in required if key not in data]
    if missing:
        fail(f"{kind} manifest missing keys: {', '.join(missing)}")
    if data.get("backup_version") != 2:
        fail(f"unsupported backup_version {data.get('backup_version')!r} (expected 2)")
    if kind == "sidecar":
        for name in ("payload", "config"):
            block = data.get(name)
            if not isinstance(block, dict):
                fail(f"sidecar {name} must be an object")
            for key in ("file", "sha256", "plain_sha256", "byte_size", "encryption"):
                if key not in block:
                    fail(f"sidecar {name}.{key} missing")
            sha = block["sha256"]
            if not (isinstance(sha, str) and len(sha) == 64):
                fail(f"sidecar {name}.sha256 is not a sha256 hex digest")
    else:
        for key in ("uploads", "counts"):
            if not isinstance(data.get(key), dict):
                fail(f"internal {key} must be an object")


def build_sidecar(args: argparse.Namespace) -> None:
    internal = load(args.internal)
    validate(internal, "internal")
    sidecar = {
        "backup_version": 2,
        "created_at": internal["created_at"],
        "hostname": internal["hostname"],
        "commit": internal["commit"],
        "schema_version": internal["schema_version"],
        "host": internal.get("host", internal["hostname"]),
        "uploads": internal["uploads"],
        "counts": internal["counts"],
        "payload": {
            "file": args.payload_file,
            "sha256": args.payload_sha256,
            "plain_sha256": args.payload_plain_sha256,
            "byte_size": args.payload_bytes,
            "encryption": args.encryption,
        },
        "config": {
            "file": args.config_file,
            "sha256": args.config_sha256,
            "plain_sha256": args.config_plain_sha256,
            "byte_size": args.config_bytes,
            "encryption": args.encryption,
        },
    }
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(sidecar, handle, indent=2)
        handle.write("\n")


def compare(args: argparse.Namespace) -> None:
    internal = load(args.internal)
    sidecar = load(args.sidecar)
    validate(internal, "internal")
    validate(sidecar, "sidecar")
    for key in ("created_at", "hostname", "commit", "schema_version", "uploads", "counts"):
        if internal[key] != sidecar.get(key):
            fail(f"internal/sidecar mismatch on {key}: {internal[key]!r} != {sidecar.get(key)!r}")


def pair(args: argparse.Namespace) -> None:
    data = {}
    for item in args.pairs:
        if "=" not in item:
            fail(f"expected key=value, got {item!r}")
        key, value = item.split("=", 1)
        data[key] = int(value) if value.isdigit() else value
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    cmd = sub.add_parser("field")
    cmd.add_argument("--file", required=True)
    cmd.add_argument("--field", required=True)
    cmd.set_defaults(func=lambda a: print(dotted(load(a.file), a.field)))

    cmd = sub.add_parser("validate")
    cmd.add_argument("file")
    cmd.add_argument("--kind", choices=("internal", "sidecar"), required=True)
    cmd.set_defaults(func=lambda a: validate(load(a.file), a.kind))

    cmd = sub.add_parser("sidecar")
    cmd.add_argument("--internal", required=True)
    cmd.add_argument("--out", required=True)
    cmd.add_argument("--payload-file", required=True)
    cmd.add_argument("--payload-sha256", required=True)
    cmd.add_argument("--payload-plain-sha256", required=True)
    cmd.add_argument("--payload-bytes", type=int, required=True)
    cmd.add_argument("--config-file", required=True)
    cmd.add_argument("--config-sha256", required=True)
    cmd.add_argument("--config-plain-sha256", required=True)
    cmd.add_argument("--config-bytes", type=int, required=True)
    cmd.add_argument("--encryption", choices=("age", "gpg"), required=True)
    cmd.set_defaults(func=build_sidecar)

    cmd = sub.add_parser("compare")
    cmd.add_argument("--internal", required=True)
    cmd.add_argument("--sidecar", required=True)
    cmd.set_defaults(func=compare)

    cmd = sub.add_parser("pair")
    cmd.add_argument("--out", required=True)
    cmd.add_argument("pairs", nargs="+")
    cmd.set_defaults(func=pair)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
