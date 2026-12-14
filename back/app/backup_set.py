"""Canonical complete-backup-set verification (M10.1.2).

A backup is usable only when all five artifacts are present, in the same
directory and internally consistent:

    <base>.tar.enc             encrypted database + uploads payload
    <base>.tar.enc.sha256      payload checksum
    <base>.config.enc          encrypted runtime config
    <base>.config.enc.sha256   config checksum
    <base>.manifest.json       external sidecar (published last)

This module is the single definition used by the API capability endpoint, the
host CLI (``scripts/backup-set.py``), ``backup-verify.sh`` and retention
pruning. It is stdlib-only, never decrypts and never needs the private key.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

CHUNK_SIZE = 1024 * 1024
PAYLOAD_SUFFIX = ".tar.enc"
CONFIG_SUFFIX = ".config.enc"
CHECKSUM_SUFFIX = ".sha256"
MANIFEST_SUFFIX = ".manifest.json"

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
ARTIFACT_REQUIRED = ("file", "sha256", "plain_sha256", "byte_size", "encryption")


@dataclass(frozen=True)
class BackupSet:
    archive: Path
    complete: bool
    reason: str = ""
    created_at: str | None = None
    payload_sha256: str | None = None
    config_sha256: str | None = None


def artifact_paths(archive: str | os.PathLike[str]) -> dict[str, Path]:
    """Return the five expected artifact paths for one archive."""
    archive = Path(archive)
    base = archive.name[: -len(PAYLOAD_SUFFIX)]
    directory = archive.parent
    return {
        "payload": archive,
        "payload_checksum": directory / (archive.name + CHECKSUM_SUFFIX),
        "config": directory / (base + CONFIG_SUFFIX),
        "config_checksum": directory / (base + CONFIG_SUFFIX + CHECKSUM_SUFFIX),
        "manifest": directory / (base + MANIFEST_SUFFIX),
    }


def file_signature(archive: str | os.PathLike[str]) -> tuple[tuple[str, int, int], ...]:
    """Size/mtime of every artifact, for memoisation keys. Missing files are -1."""
    signature = []
    for path in artifact_paths(archive).values():
        try:
            stat = path.stat()
            signature.append((str(path), stat.st_size, stat.st_mtime_ns))
        except OSError:
            signature.append((str(path), -1, -1))
    return tuple(signature)


def hash_file(path: str | os.PathLike[str]) -> str:
    """SHA-256 of a file, hashed incrementally (never read whole into memory)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_hex_digest(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        char in "0123456789abcdef" for char in value.lower()
    )


def _is_simple_name(value: object) -> bool:
    """True for a bare filename that cannot escape the backup directory."""
    return (
        isinstance(value, str)
        and value not in ("", ".", "..")
        and "/" not in value
        and "\\" not in value
        and value == Path(value).name
    )


def _checksum_file_matches(path: Path, expected: str) -> bool:
    try:
        first = path.read_text(encoding="utf-8").split()
    except (OSError, UnicodeDecodeError):
        return False
    return bool(first) and first[0] == expected


def _validate_sidecar(
    data: object, payload_name: str, config_name: str
) -> str | None:
    if not isinstance(data, dict):
        return "manifest is not a JSON object"
    missing = [key for key in SIDECAR_REQUIRED if key not in data]
    if missing:
        return f"manifest missing keys: {', '.join(missing)}"
    if data.get("backup_version") != 2:
        return f"unsupported backup_version {data.get('backup_version')!r}"
    if not isinstance(data.get("created_at"), str) or not data["created_at"]:
        return "manifest created_at is missing or not a string"
    for name, expected in (("payload", payload_name), ("config", config_name)):
        block = data.get(name)
        if not isinstance(block, dict):
            return f"manifest {name} is not an object"
        lacking = [key for key in ARTIFACT_REQUIRED if key not in block]
        if lacking:
            return f"manifest {name} missing keys: {', '.join(lacking)}"
        if not _is_simple_name(block["file"]):
            return f"manifest {name}.file is not a plain filename: {block['file']!r}"
        if block["file"] != expected:
            return f"manifest describes {name} {block['file']!r}, expected {expected!r}"
        if not _is_hex_digest(block["sha256"]):
            return f"manifest {name}.sha256 is not a sha256 hex digest"
        if not _is_hex_digest(block["plain_sha256"]):
            return f"manifest {name}.plain_sha256 is not a sha256 hex digest"
        if block.get("encryption") not in ("age", "gpg"):
            return f"manifest {name}.encryption is not age or gpg"
    return None


def verify_set(archive: str | os.PathLike[str]) -> BackupSet:
    """Verify all five artifacts without decrypting anything."""
    archive = Path(archive)
    paths = artifact_paths(archive)

    try:
        if not paths["payload"].is_file() or paths["payload"].stat().st_size == 0:
            return BackupSet(archive, False, "payload missing or empty")
    except OSError:
        return BackupSet(archive, False, "payload is not readable")

    try:
        manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    except OSError:
        return BackupSet(archive, False, "manifest missing or unreadable")
    except (ValueError, UnicodeDecodeError):
        return BackupSet(archive, False, "manifest is not valid JSON")

    invalid = _validate_sidecar(manifest, archive.name, paths["config"].name)
    if invalid:
        return BackupSet(archive, False, invalid)

    try:
        payload_sha = hash_file(paths["payload"])
    except OSError:
        return BackupSet(archive, False, "payload is not readable")
    if payload_sha != manifest["payload"]["sha256"]:
        return BackupSet(archive, False, "payload sha256 does not match the manifest")
    if not _checksum_file_matches(paths["payload_checksum"], payload_sha):
        return BackupSet(archive, False, "payload checksum file is missing or wrong")

    try:
        if not paths["config"].is_file() or paths["config"].stat().st_size == 0:
            return BackupSet(archive, False, "config artifact missing or empty")
    except OSError:
        return BackupSet(archive, False, "config artifact is not readable")
    try:
        config_sha = hash_file(paths["config"])
    except OSError:
        return BackupSet(archive, False, "config artifact is not readable")
    if config_sha != manifest["config"]["sha256"]:
        return BackupSet(archive, False, "config sha256 does not match the manifest")
    if not _checksum_file_matches(paths["config_checksum"], config_sha):
        return BackupSet(archive, False, "config checksum file is missing or wrong")

    return BackupSet(
        archive=archive,
        complete=True,
        reason="complete set verified",
        created_at=manifest["created_at"],
        payload_sha256=payload_sha,
        config_sha256=config_sha,
    )
