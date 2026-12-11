"""Real-function tests for _local_backup_status (M10.1.1).

These call the function that /system/capabilities uses, against temporary
directories. No copy of the logic is re-implemented here.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.main import _local_backup_status


def _write_backup(
    root: Path,
    *,
    created_at: datetime,
    content: bytes = b"backup-bytes" * 256,
    sidecar: bool = True,
    sidecar_json: bool = True,
    claimed_sha: str | None = None,
) -> Path:
    daily = root / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    base = f"pos-backup-testhost-{created_at.strftime('%Y%m%dT%H%M%SZ')}"
    archive = daily / f"{base}.tar.enc"
    archive.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    os.utime(archive, (created_at.timestamp(), created_at.timestamp()))

    if sidecar:
        manifest = {
            "backup_version": 2,
            "created_at": created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "hostname": "testhost",
            "commit": "abc1234",
            "schema_version": 20261210120000,
            "uploads": {"file_count": 1, "byte_size": len(content)},
            "counts": {"orders": 1},
            "payload": {
                "file": archive.name,
                "sha256": claimed_sha or digest,
                "plain_sha256": "0" * 64,
                "byte_size": len(content),
                "encryption": "age",
            },
            "config": {
                "file": f"{base}.config.tar.enc",
                "sha256": "0" * 64,
                "plain_sha256": "0" * 64,
                "byte_size": 1,
                "encryption": "age",
            },
        }
        text = json.dumps(manifest) if sidecar_json else "{not valid json"
        (daily / f"{base}.manifest.json").write_text(text, encoding="utf-8")
    return archive


def test_missing_directory_is_unconfigured(tmp_path: Path) -> None:
    assert _local_backup_status(tmp_path / "does-not-exist") == "unconfigured"


def test_empty_daily_directory_is_unconfigured(tmp_path: Path) -> None:
    (tmp_path / "daily").mkdir()
    assert _local_backup_status(tmp_path) == "unconfigured"


def test_missing_sidecar_is_failed(tmp_path: Path) -> None:
    _write_backup(tmp_path, created_at=datetime.now(timezone.utc), sidecar=False)
    assert _local_backup_status(tmp_path) == "failed"


def test_invalid_sidecar_json_is_failed(tmp_path: Path) -> None:
    _write_backup(tmp_path, created_at=datetime.now(timezone.utc), sidecar_json=False)
    assert _local_backup_status(tmp_path) == "failed"


def test_checksum_mismatch_is_failed(tmp_path: Path) -> None:
    _write_backup(tmp_path, created_at=datetime.now(timezone.utc), claimed_sha="0" * 64)
    assert _local_backup_status(tmp_path) == "failed"


def test_truncated_archive_is_failed(tmp_path: Path) -> None:
    archive = _write_backup(tmp_path, created_at=datetime.now(timezone.utc))
    archive.write_bytes(archive.read_bytes()[:8])
    assert _local_backup_status(tmp_path) == "failed"


def test_recent_verified_archive_is_available(tmp_path: Path) -> None:
    _write_backup(tmp_path, created_at=datetime.now(timezone.utc))
    assert _local_backup_status(tmp_path) == "available"


def test_old_verified_archive_is_stale(tmp_path: Path) -> None:
    _write_backup(tmp_path, created_at=datetime.now(timezone.utc) - timedelta(hours=50))
    assert _local_backup_status(tmp_path) == "stale"


def test_corrupt_latest_shadows_older_valid_archive(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    _write_backup(tmp_path, created_at=now - timedelta(hours=2), content=b"old" * 64)
    _write_backup(
        tmp_path,
        created_at=now,
        content=b"new" * 64,
        claimed_sha="f" * 64,
    )
    assert _local_backup_status(tmp_path) == "failed"


def test_does_not_read_whole_file_into_memory(tmp_path: Path, monkeypatch) -> None:
    _write_backup(tmp_path, created_at=datetime.now(timezone.utc))

    def _explode(self):  # pragma: no cover - only runs on regression
        raise AssertionError("read_bytes() must not be used for backup archives")

    monkeypatch.setattr(Path, "read_bytes", _explode)
    assert _local_backup_status(tmp_path) == "available"


def test_env_backup_root_is_used_when_no_argument(tmp_path: Path, monkeypatch) -> None:
    _write_backup(tmp_path, created_at=datetime.now(timezone.utc))
    monkeypatch.setenv("BACKUP_ROOT", str(tmp_path))
    assert _local_backup_status() == "available"
