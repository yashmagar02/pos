"""Regression guard for the local LAN Compose overlay (M7b).

The local overlay replaces the base ``back`` volume list with ``!override``.
That must not drop the read-only backup-root mount: the API uses
``BACKUP_ROOT=/backups`` to report whether a verified backup set exists.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _render_local_compose() -> dict | None:
    if shutil.which("docker") is None:
        return None
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(REPO_ROOT / "config.env.local.example"),
            "-f",
            str(REPO_ROOT / "docker-compose.yml"),
            "-f",
            str(REPO_ROOT / "docker-compose.local.yml"),
            "config",
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        pytest.fail(f"docker compose config failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def test_local_overlay_declares_backup_mount() -> None:
    # Static guard so removing the mount fails even where Compose is unavailable.
    text = (REPO_ROOT / "docker-compose.local.yml").read_text(encoding="utf-8")
    assert "- ./backups:/backups:ro" in text


def test_local_overlay_backend_sees_backups_read_only() -> None:
    config = _render_local_compose()
    if config is None:
        pytest.skip("docker compose CLI unavailable; static guard still ran")

    back = config["services"]["back"]
    assert back["environment"]["BACKUP_ROOT"] == "/backups"
    mounts = {volume["target"]: volume for volume in back.get("volumes", [])}
    assert "/backups" in mounts, "local overlay dropped the backup-root mount"
    assert mounts["/backups"].get("read_only") is True
    # The local overlay intentionally drops the base source-tree mount.
    assert "/app" not in mounts
