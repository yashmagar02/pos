"""Real-function tests for _local_backup_status (M10.1.1/M10.1.2).

These call the function that /system/capabilities uses, against temporary
directories. No copy of the logic is re-implemented here. Every fixture builds
the canonical five-artifact set so the status reflects the real rule.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from app.main import _local_backup_status


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_set(
    root: Path,
    *,
    created_at: datetime,
    payload: bytes = b"backup-bytes" * 256,
    config: bytes = b"config-bytes" * 32,
    manifest: bool = True,
    manifest_json: bool = True,
    payload_checksum: bool = True,
    config_artifact: bool = True,
    config_checksum: bool = True,
    claimed_payload_sha: str | None = None,
    claimed_config_sha: str | None = None,
    manifest_payload_file: str | None = None,
) -> SimpleNamespace:
    daily = root / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    base = f"pos-backup-testhost-{created_at.strftime('%Y%m%dT%H%M%SZ')}"
    archive = daily / f"{base}.tar.enc"
    config_file = daily / f"{base}.config.enc"
    manifest_file = daily / f"{base}.manifest.json"

    archive.write_bytes(payload)
    os.utime(archive, (created_at.timestamp(), created_at.timestamp()))

    if config_artifact:
        config_file.write_bytes(config)
    if payload_checksum:
        (daily / f"{archive.name}.sha256").write_text(
            f"{_sha(payload)}  {archive.name}\n", encoding="utf-8"
        )
    if config_checksum:
        (daily / f"{config_file.name}.sha256").write_text(
            f"{_sha(config)}  {config_file.name}\n", encoding="utf-8"
        )

    if manifest:
        sidecar = {
            "backup_version": 2,
            "created_at": created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "hostname": "testhost",
            "commit": "abc1234",
            "schema_version": 20261210120000,
            "uploads": {"file_count": 1, "byte_size": len(payload)},
            "counts": {"orders": 1},
            "payload": {
                "file": manifest_payload_file or archive.name,
                "sha256": claimed_payload_sha or _sha(payload),
                "plain_sha256": "0" * 64,
                "byte_size": len(payload),
                "encryption": "age",
            },
            "config": {
                "file": config_file.name,
                "sha256": claimed_config_sha or _sha(config),
                "plain_sha256": "0" * 64,
                "byte_size": len(config),
                "encryption": "age",
            },
        }
        text = json.dumps(sidecar) if manifest_json else "{not valid json"
        manifest_file.write_text(text, encoding="utf-8")

    return SimpleNamespace(
        base=base,
        archive=archive,
        config=config_file,
        manifest=manifest_file,
        payload_checksum=daily / f"{archive.name}.sha256",
        config_checksum=daily / f"{config_file.name}.sha256",
    )


def test_missing_directory_is_unconfigured(tmp_path: Path) -> None:
    assert _local_backup_status(tmp_path / "does-not-exist") == "unconfigured"


def test_empty_daily_directory_is_unconfigured(tmp_path: Path) -> None:
    (tmp_path / "daily").mkdir()
    assert _local_backup_status(tmp_path) == "unconfigured"


def test_missing_manifest_is_failed(tmp_path: Path) -> None:
    _write_set(tmp_path, created_at=datetime.now(timezone.utc), manifest=False)
    assert _local_backup_status(tmp_path) == "failed"


def test_invalid_manifest_json_is_failed(tmp_path: Path) -> None:
    _write_set(tmp_path, created_at=datetime.now(timezone.utc), manifest_json=False)
    assert _local_backup_status(tmp_path) == "failed"


def test_missing_payload_checksum_is_failed(tmp_path: Path) -> None:
    _write_set(tmp_path, created_at=datetime.now(timezone.utc), payload_checksum=False)
    assert _local_backup_status(tmp_path) == "failed"


def test_missing_config_artifact_is_failed(tmp_path: Path) -> None:
    _write_set(tmp_path, created_at=datetime.now(timezone.utc), config_artifact=False)
    assert _local_backup_status(tmp_path) == "failed"


def test_missing_config_checksum_is_failed(tmp_path: Path) -> None:
    _write_set(tmp_path, created_at=datetime.now(timezone.utc), config_checksum=False)
    assert _local_backup_status(tmp_path) == "failed"


def test_mismatched_payload_hash_is_failed(tmp_path: Path) -> None:
    _write_set(
        tmp_path, created_at=datetime.now(timezone.utc), claimed_payload_sha="0" * 64
    )
    assert _local_backup_status(tmp_path) == "failed"


def test_mismatched_config_hash_is_failed(tmp_path: Path) -> None:
    _write_set(
        tmp_path, created_at=datetime.now(timezone.utc), claimed_config_sha="0" * 64
    )
    assert _local_backup_status(tmp_path) == "failed"


def test_wrong_artifact_name_in_manifest_is_failed(tmp_path: Path) -> None:
    _write_set(
        tmp_path,
        created_at=datetime.now(timezone.utc),
        manifest_payload_file="another-backup.tar.enc",
    )
    assert _local_backup_status(tmp_path) == "failed"


def test_truncated_archive_is_failed(tmp_path: Path) -> None:
    written = _write_set(tmp_path, created_at=datetime.now(timezone.utc))
    written.archive.write_bytes(written.archive.read_bytes()[:8])
    assert _local_backup_status(tmp_path) == "failed"


def test_recent_complete_set_is_available(tmp_path: Path) -> None:
    _write_set(tmp_path, created_at=datetime.now(timezone.utc))
    assert _local_backup_status(tmp_path) == "available"


def test_stale_complete_set_is_stale(tmp_path: Path) -> None:
    _write_set(tmp_path, created_at=datetime.now(timezone.utc) - timedelta(hours=50))
    assert _local_backup_status(tmp_path) == "stale"


def test_corrupt_latest_set_shadows_older_valid_set(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    _write_set(
        tmp_path, created_at=now - timedelta(hours=2), payload=b"old" * 64
    )
    _write_set(
        tmp_path,
        created_at=now,
        payload=b"new" * 64,
        claimed_payload_sha="f" * 64,
    )
    assert _local_backup_status(tmp_path) == "failed"


def test_cache_invalidates_when_config_artifacts_change(tmp_path: Path) -> None:
    written = _write_set(tmp_path, created_at=datetime.now(timezone.utc))
    assert _local_backup_status(tmp_path) == "available"

    written.config.write_bytes(b"tampered-config")
    assert _local_backup_status(tmp_path) == "failed"

    written.config.write_bytes(b"config-bytes" * 32)
    (tmp_path / "daily" / f"{written.config.name}.sha256").write_text(
        f"{_sha(b'config-bytes' * 32)}  {written.config.name}\n", encoding="utf-8"
    )
    assert _local_backup_status(tmp_path) == "available"


def test_does_not_read_whole_file_into_memory(tmp_path: Path, monkeypatch) -> None:
    _write_set(tmp_path, created_at=datetime.now(timezone.utc))

    def _explode(self):  # pragma: no cover - only runs on regression
        raise AssertionError("read_bytes() must not be used for backup archives")

    monkeypatch.setattr(Path, "read_bytes", _explode)
    assert _local_backup_status(tmp_path) == "available"


def test_env_backup_root_is_used_when_no_argument(tmp_path: Path, monkeypatch) -> None:
    _write_set(tmp_path, created_at=datetime.now(timezone.utc))
    monkeypatch.setenv("BACKUP_ROOT", str(tmp_path))
    assert _local_backup_status() == "available"
