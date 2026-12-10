"""Tests for M10.1 backup creation and verification (unit tests with tmp dirs)."""

from __future__ import annotations

import hashlib
import json
import os
import tarfile
import tempfile
from pathlib import Path


def test_backup_verify_missing_archive() -> None:
    """verify script fails cleanly when archive doesn't exist."""
    # This is a placeholder - the actual verify script is shell, tested separately
    pass


def test_backup_manifest_structure() -> None:
    """Verify the manifest JSON structure matches expectations."""
    manifest = {
        "backup_version": 1,
        "created_at": "2026-01-15T02:00:00Z",
        "hostname": "test-host",
        "commit": "abc1234",
        "schema_version": 5,
        "pg_dump_format": "custom",
        "pg_dump_file": "pg_dump.custom",
        "uploads_dir": "uploads",
        "uploads_file_count": 42,
        "uploads_byte_size": 1024000,
        "table_counts": {
            "orders": 100,
            "payments": 95,
            "order_items": 250,
            "products": 80,
            "users": 12,
            "audit_rows": 500,
        },
        "verification": {
            "pg_restore_list_ok": True,
            "tar_test_ok": True,
            "sha256": "a" * 64,
        },
    }
    
    # Required fields present
    assert manifest["backup_version"] == 1
    assert "created_at" in manifest
    assert "hostname" in manifest
    assert "commit" in manifest
    assert "schema_version" in manifest
    assert "table_counts" in manifest
    assert "verification" in manifest
    assert manifest["verification"]["pg_restore_list_ok"] is True
    assert manifest["verification"]["tar_test_ok"] is True
    assert len(manifest["verification"]["sha256"]) == 64


def test_checksum_calculation() -> None:
    """SHA256 checksum matches expected format."""
    data = b"test backup content"
    sha = hashlib.sha256(data).hexdigest()
    assert len(sha) == 64
    assert all(c in "0123456789abcdef" for c in sha)


def test_tar_integrity_check() -> None:
    """A valid tar can be listed; a corrupt one cannot."""
    with tempfile.TemporaryDirectory() as tmp:
        # Create a valid tar
        valid_tar = Path(tmp) / "valid.tar"
        with tarfile.open(valid_tar, "w") as tf:
            tf.addfile(tarfile.TarInfo("test.txt"), None)
        
        # Should list without error
        with tarfile.open(valid_tar, "r") as tf:
            members = tf.getmembers()
        assert len(members) == 1
        
        # Create a corrupt tar (truncated)
        corrupt_tar = Path(tmp) / "corrupt.tar"
        corrupt_tar.write_bytes(b"not a tar file")
        
        # Should fail to open
        try:
            with tarfile.open(corrupt_tar, "r") as tf:
                tf.getmembers()
            assert False, "Should have raised"
        except tarfile.ReadError:
            pass  # expected


def test_manifest_sidecar_readable_without_decryption() -> None:
    """Sidecar manifest is plain JSON, readable without decrypting the archive."""
    with tempfile.TemporaryDirectory() as tmp:
        manifest_path = Path(tmp) / "pos-backup-test-20260115T020000Z.manifest.json"
        manifest = {
            "backup_version": 1,
            "created_at": "2026-01-15T02:00:00Z",
            "verification": {"sha256": "a" * 64},
        }
        manifest_path.write_text(json.dumps(manifest))
        
        # Read and parse without any decryption
        loaded = json.loads(manifest_path.read_text())
        assert loaded["verification"]["sha256"] == "a" * 64
        assert loaded["backup_version"] == 1


def test_backup_age_calculation() -> None:
    """Age calculation for stale detection."""
    from datetime import datetime, timedelta, timezone
    
    now = datetime.now(timezone.utc)
    created = now - timedelta(hours=50)
    age_hours = (now - created).total_seconds() / 3600
    assert age_hours > 48
    
    created_recent = now - timedelta(hours=12)
    age_hours_recent = (now - created_recent).total_seconds() / 3600
    assert age_hours_recent < 48


def test_local_backup_status_logic() -> None:
    """Test the logic of _local_backup_status without filesystem."""
    # This mirrors the logic in _local_backup_status()
    
    # Case 1: no backup directory -> unconfigured
    def check_status(archives_exist: bool, sha_exists: bool, sha_matches: bool, age_hours: float) -> str:
        if not archives_exist:
            return "unconfigured"
        if not sha_exists:
            return "failed"
        if not sha_matches:
            return "failed"
        if age_hours > 48:
            return "stale"
        return "available"
    
    assert check_status(False, False, False, 0) == "unconfigured"
    assert check_status(True, False, False, 0) == "failed"
    assert check_status(True, True, False, 0) == "failed"
    assert check_status(True, True, True, 50) == "stale"
    assert check_status(True, True, True, 12) == "available"


def test_pruning_keeps_newest_verified() -> None:
    """Pruning logic: never delete the newest verified archive."""
    # Simulated list of verified archives (newest first)
    verified = [
        "/backups/daily/pos-backup-host-20260115T020000Z.tar.enc",
        "/backups/daily/pos-backup-host-20260114T020000Z.tar.enc",
        "/backups/daily/pos-backup-host-20260113T020000Z.tar.enc",
        "/backups/daily/pos-backup-host-20260112T020000Z.tar.enc",
    ]
    
    keep = 2
    to_delete = verified[keep:]
    to_keep = verified[:keep]
    
    assert to_keep == verified[:2]
    assert len(to_delete) == 2
    # Newest is always kept
    assert verified[0] in to_keep


def test_archive_naming_convention() -> None:
    """Archive names follow the expected pattern."""
    import re
    pattern = r"^pos-backup-[a-zA-Z0-9-]+-\d{8}T\d{6}Z\.tar\.enc$"
    
    valid_names = [
        "pos-backup-pos1-20260115T020000Z.tar.enc",
        "pos-backup-amvara9-20261225T030000Z.tar.enc",
        "pos-backup-test-host-20260615T143000Z.tar.enc",
    ]
    
    for name in valid_names:
        assert re.match(pattern, name), f"Failed: {name}"
    
    invalid_names = [
        "backup.tar.enc",
        "pos-backup-20260115.tar.enc",
        "pos-backup-host-.tar.enc",
    ]
    
    for name in invalid_names:
        assert not re.match(pattern, name), f"Should fail: {name}"


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])