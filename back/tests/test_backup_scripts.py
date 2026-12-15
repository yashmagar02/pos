"""End-to-end tests for scripts/backup-create.sh, backup-verify.sh and the
demo-reset guard (M10.1.1).

Real scripts run in bash with a PATH-stubbed docker/age, so no database is
touched and no destructive command ever runs. Skipped where bash is unusable
(the Windows checkout uses a broken WSL bash) - CI backend tests run these.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

def _repo_root() -> Path:
    here = Path(__file__).resolve().parents[2]
    for candidate in (here, Path("/repo"), Path(os.getenv("POS_REPO_ROOT", "/repo"))):
        if (candidate / "scripts" / "backup-create.sh").is_file():
            return candidate
    return here


REPO = _repo_root()
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or BASH is None,
    reason="bash-based script tests run in the Linux backend job",
)

DOCKER_STUB = """#!/usr/bin/env bash
set -u
echo "docker $*" >> "${STUB_LOG:-/dev/null}"
case "$*" in
  *pg_dump*)               cat "$STUB_DUMP"; exit 0 ;;
  *pg_restore*--list*)     cat >/dev/null; exit 0 ;;
  *info)                   exit 0 ;;
  *psql*"-f -"*)           cat >/dev/null
                           code="${STUB_COUNTS_EXIT:-0}"
                           [ "$code" -eq 0 ] || exit "$code"
                           printf '%s\\n' "$STUB_COUNTS_JSON"; exit 0 ;;
  *psql*schema_version*)   printf '%s\\n' "${STUB_SCHEMA_VERSION:-20261210120000}"; exit 0 ;;
  *pg_database_size*)      [ "${STUB_DB_SIZE_EXIT:-0}" -eq 0 ] || exit 1
                           printf '%s\\n' "${STUB_DB_BYTES:-1048576}"; exit 0 ;;
  *"-C /app"*)
    if [ -n "${STUB_UPLOADS_MUTATE:-}" ]; then
      "$STUB_UPLOADS_MUTATE" "$STUB_UPLOADS_PARENT/uploads" || exit 98
    fi
    tar -C "$STUB_UPLOADS_PARENT" -cf - uploads; exit 0 ;;
esac
echo "docker stub: unhandled: $*" >&2
exit 99
"""

AGE_STUB = """#!/usr/bin/env bash
set -eu
out=""; src=""; rec=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o|--output) out="$2"; shift 2 ;;
    -r|--recipient) rec="$2"; shift 2 ;;
    -i|--identity) shift 2 ;;
    -d|--decrypt) shift ;;
    *) src="$1"; shift ;;
  esac
done
[ -n "$out" ] || { echo "age stub: no output file" >&2; exit 2; }
if [ "${AGE_STRICT:-0}" -eq 1 ]; then
  case "$rec" in
    age1strictvalid*) : ;;
    *)
      echo "age: error: failed to parse recipient \\"$rec\\": invalid checksum" >&2
      exit 1 ;;
  esac
fi
cp "$src" "$out"
# M10.2a.1: sample the staging directory while payload, plaintext tar and the
# ciphertext all exist (backup-create.sh removes the plain tar right after this).
# Appended: age also encrypts the config later, so the caller takes the maximum.
if [ -n "${STUB_PEAK_LOG:-}" ]; then
  du -s --block-size=1 "$(dirname "$out")" | awk '{print $1}' >> "$STUB_PEAK_LOG"
fi
"""

GUARD_CREATE_STUB = """#!/usr/bin/env bash
set -eu
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    --result-file) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
[ "${GUARD_CREATE_EXIT:-0}" -eq 0 ] || exit "${GUARD_CREATE_EXIT}"
cp "$GUARD_RESULT_SRC" "$out"
echo "create ok"
"""

GUARD_VERIFY_STUB = """#!/usr/bin/env bash
echo "verify $*" >> "$GUARD_LOG"
exit "${GUARD_VERIFY_EXIT:-0}"
"""

GUARD_DOCKER_STUB = """#!/usr/bin/env bash
echo "docker $*" >> "$GUARD_LOG"
exit 0
"""

DEPLOY_CREATE_STUB = """#!/usr/bin/env bash
set -eu
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    --result-file) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
echo "create" >> "$GUARD_LOG"
[ "${GUARD_CREATE_EXIT:-0}" -eq 0 ] || exit "${GUARD_CREATE_EXIT}"
cp "$GUARD_RESULT_SRC" "$out"
"""

DEPLOY_DB_STUB = """#!/usr/bin/env bash
echo "docker $*" >> "$GUARD_LOG"
[ "${STUB_DAEMON_DOWN:-0}" -eq 0 ] || exit 1
case "$*" in
  *"config --format json"*)
    [ "${STUB_CONFIG_FAIL:-0}" -eq 0 ] || exit 1
    if [ "${STUB_JSON_GARBAGE:-0}" -eq 1 ]; then echo "not-json"; else echo '{"name":"pos"}'; fi
    exit 0 ;;
  *"config --quiet"*)
    [ "${STUB_CONFIG_FAIL:-0}" -eq 0 ] || exit 1
    exit 0 ;;
  *"ps -q db"*)
    [ "${STUB_PS_FAIL:-0}" -eq 0 ] || exit 1
    if [ "${STUB_RUNNING:-1}" -eq 1 ]; then echo "dbcontainer"; fi
    exit 0 ;;
  *"ps -a -q db"*)
    [ "${STUB_PSA_FAIL:-0}" -eq 0 ] || exit 1
    if [ "${STUB_DB_STOPPED:-0}" -eq 1 ]; then echo "dbcontainer"; fi
    exit 0 ;;
  *"volume ls"*)
    [ "${STUB_VOLUME_FAIL:-0}" -eq 0 ] || exit 1
    if [ "${STUB_VOLUME_EXISTS:-0}" -eq 1 ]; then echo "pos_pgdata"; fi
    exit 0 ;;
esac
exit 0
"""


def _stub(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8", newline="\n")
    path.chmod(0o755)


def _sha(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


@pytest.fixture()
def workspace(tmp_path: Path) -> SimpleNamespace:
    root = tmp_path / "backups"
    root.mkdir()
    uploads_parent = tmp_path / "app"
    uploads = uploads_parent / "uploads" / "1" / "products"
    uploads.mkdir(parents=True)
    (uploads / "a.jpg").write_bytes(b"image-bytes")
    (uploads_parent / "uploads" / "keep.txt").write_text("hi", encoding="utf-8")

    dump = tmp_path / "dump.bin"
    dump.write_bytes(b"PGDMP" + b"x" * 512)
    config = tmp_path / "config.env"
    config.write_text("SECRET_KEY=test\nPOSTGRES_PASSWORD=test\n", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir / "docker", DOCKER_STUB)
    _stub(bin_dir / "age", AGE_STUB)
    _stub(bin_dir / "curl", "#!/usr/bin/env bash\nexit 0\n")

    (root / "age-recipient.txt").write_text("age1testrecipient\n", encoding="utf-8")
    # M10.1.2: the private key lives outside the backup root.
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "age-identity.txt").write_text("AGE-SECRET-KEY-TEST\n", encoding="utf-8")

    env = dict(os.environ)
    env.update(
        {
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "BACKUP_ROOT": str(root),
            "BACKUP_CONFIG_FILE": str(config),
            "BACKUP_ENCRYPTION": "age",
            "BACKUP_MIN_FREE_BYTES": "0",
            "BACKUP_UPLOADS_DIR": str(uploads_parent / "uploads"),
            "STUB_DB_BYTES": "1048576",
            "BACKUP_AGE_RECIPIENT_FILE": str(root / "age-recipient.txt"),
            "BACKUP_AGE_IDENTITY_FILE": str(keys / "age-identity.txt"),
            "POSTGRES_CONTAINER": "pgstub",
            "BACK_CONTAINER": "appstub",
            "STUB_LOG": str(tmp_path / "docker.log"),
            "STUB_DUMP": str(dump),
            "STUB_UPLOADS_PARENT": str(uploads_parent),
            "STUB_COUNTS_JSON": json.dumps(
                {
                    "orders": 3,
                    "order_items": 5,
                    "order_payments": 2,
                    "products": 4,
                    "users": 2,
                    "reservations": 1,
                    "waiting_list_entries": 0,
                    "print_jobs": 0,
                    "order_change_events": 0,
                    "tenant_activity_events": 7,
                }
            ),
            "STUB_SCHEMA_VERSION": "20261210120000",
        }
    )
    return SimpleNamespace(root=root, env=env, tmp=tmp_path, config=config)


def _run(script: Path, *args: str, env: dict, cwd: Path) -> object:
    import subprocess

    return subprocess.run(
        [BASH, str(script), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd),
    )


def _create(workspace, *args):
    return _run(
        REPO / "scripts" / "backup-create.sh", *args, env=workspace.env, cwd=workspace.tmp
    )


def _verify(workspace, *args, env=None, cwd=None):
    return _run(
        REPO / "scripts" / "backup-verify.sh",
        *args,
        env=env or workspace.env,
        cwd=cwd or workspace.tmp,
    )


def _archives(root: Path) -> list[Path]:
    return sorted((root / "daily").glob("pos-backup-*.tar.enc"))


def test_two_consecutive_backups_verify_normal_and_full(workspace) -> None:
    first = _create(workspace)
    assert first.returncode == 0, first.stderr
    time.sleep(1.1)
    second = _create(workspace)
    assert second.returncode == 0, second.stderr

    archives = _archives(workspace.root)
    assert len(archives) == 2, archives
    assert archives[0].name != archives[1].name

    for archive in archives:
        normal = _verify(workspace, str(archive))
        assert normal.returncode == 0, normal.stdout + normal.stderr
        assert "VERIFICATION PASSED" in normal.stdout
        full = _verify(workspace, "--full", str(archive))
        assert full.returncode == 0, full.stdout + full.stderr
        assert "not a restore" in full.stdout
        assert not os.path.exists(str(archive) + ".plain.tar")


def test_manifest_counts_come_from_the_query(workspace) -> None:
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]
    sidecar = archive.parent / (archive.name[: -len(".tar.enc")] + ".manifest.json")
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    assert data["counts"]["orders"] == 3
    assert data["counts"]["tenant_activity_events"] == 7
    assert data["payload"]["sha256"] == _sha(archive.read_bytes())
    # the config artifact is encrypted and has no plaintext counterpart
    assert data["config"]["file"].endswith(".config.enc")
    assert not (archive.parent / "config.env").exists()
    assert not any(p.name.endswith(".plain.tar") for p in archive.parent.iterdir())


def test_verify_latest_and_absolute_path_from_unrelated_cwd(workspace) -> None:
    assert _create(workspace).returncode == 0
    elsewhere = workspace.tmp / "elsewhere"
    elsewhere.mkdir()

    latest = _verify(workspace, "--root", str(workspace.root), cwd=elsewhere)
    assert latest.returncode == 0, latest.stdout + latest.stderr

    archive = _archives(workspace.root)[0]
    absolute = _verify(workspace, str(archive), cwd=elsewhere)
    assert absolute.returncode == 0, absolute.stdout + absolute.stderr


def test_verify_rejects_tampered_archive(workspace) -> None:
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]
    archive.write_bytes(archive.read_bytes() + b"tampered")
    result = _verify(workspace, str(archive))
    assert result.returncode != 0
    assert "payload sha256 does not match" in result.stderr


def test_verify_rejects_truncated_archive(workspace) -> None:
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]
    archive.write_bytes(archive.read_bytes()[:4])
    result = _verify(workspace, str(archive))
    assert result.returncode != 0


def test_verify_rejects_missing_sidecar(workspace) -> None:
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]
    (archive.parent / (archive.name[: -len(".tar.enc")] + ".manifest.json")).unlink()
    result = _verify(workspace, str(archive))
    assert result.returncode != 0
    assert "manifest missing" in result.stderr


def test_verify_rejects_invalid_sidecar_json(workspace) -> None:
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]
    sidecar = archive.parent / (archive.name[: -len(".tar.enc")] + ".manifest.json")
    sidecar.write_text("{not json", encoding="utf-8")
    result = _verify(workspace, str(archive))
    assert result.returncode != 0


def test_verify_rejects_sidecar_for_another_archive(workspace) -> None:
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]
    sidecar = archive.parent / (archive.name[: -len(".tar.enc")] + ".manifest.json")
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    data["payload"]["file"] = "some-other-backup.tar.enc"
    sidecar.write_text(json.dumps(data), encoding="utf-8")
    result = _verify(workspace, str(archive))
    assert result.returncode != 0
    assert "describes" in result.stderr


def test_full_verify_needs_the_identity_key(workspace) -> None:
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]
    env = dict(workspace.env)
    env["BACKUP_AGE_IDENTITY_FILE"] = str(workspace.tmp / "missing-identity.txt")
    result = _verify(workspace, "--full", str(archive), env=env)
    assert result.returncode != 0
    assert "identity missing" in result.stderr


def test_create_fails_without_encryption_recipient(workspace) -> None:
    env = dict(workspace.env)
    env["BACKUP_ENCRYPTION"] = "gpg"
    env["BACKUP_GPG_RECIPIENT"] = ""
    result = _run(
        REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp
    )
    assert result.returncode != 0
    assert "gpg" in result.stderr
    assert _archives(workspace.root) == []


def test_create_selects_age_from_the_documented_config_key(workspace) -> None:
    """Only AGE_PUBLIC_KEY in config.env, no recipient file, auto encryption."""
    workspace.config.write_text(
        "SECRET_KEY=test\nAGE_PUBLIC_KEY=age1cfgonly9x2q8v3m4n5p6r7s8t9u0v\n",
        encoding="utf-8",
    )
    (workspace.root / "age-recipient.txt").unlink()
    env = dict(workspace.env)
    env.pop("BACKUP_AGE_RECIPIENT_FILE", None)
    env["BACKUP_ENCRYPTION"] = "auto"
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode == 0, result.stderr
    assert "encrypted: age" in result.stdout
    assert len(_archives(workspace.root)) == 1


def test_create_fails_before_work_without_any_age_recipient(workspace) -> None:
    workspace.config.write_text("SECRET_KEY=test\n", encoding="utf-8")
    (workspace.root / "age-recipient.txt").unlink()
    env = dict(workspace.env)
    env.pop("BACKUP_AGE_RECIPIENT_FILE", None)
    env.pop("AGE_PUBLIC_KEY", None)
    env["BACKUP_ENCRYPTION"] = "auto"
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode != 0
    assert "no encryption available" in result.stderr
    assert _archives(workspace.root) == []


def test_create_rejects_a_malformed_age_recipient(workspace) -> None:
    workspace.config.write_text(
        "SECRET_KEY=test\nAGE_PUBLIC_KEY=not-an-age-key\n", encoding="utf-8"
    )
    (workspace.root / "age-recipient.txt").unlink()
    env = dict(workspace.env)
    env.pop("BACKUP_AGE_RECIPIENT_FILE", None)
    env["BACKUP_ENCRYPTION"] = "auto"
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode != 0
    assert "malformed age recipient" in result.stderr
    assert _archives(workspace.root) == []


def test_create_never_reads_or_exposes_the_private_identity(workspace) -> None:
    env = dict(workspace.env)
    env["BACKUP_AGE_IDENTITY_FILE"] = str(workspace.tmp / "missing-identity.txt")
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode == 0, result.stderr
    assert "AGE-SECRET-KEY-TEST" not in result.stdout + result.stderr


def test_create_rejects_recipient_before_lock_dump_or_docker(workspace) -> None:
    """A shape-valid but unusable recipient must die in the age preflight."""
    workspace.config.write_text(
        "SECRET_KEY=test\nAGE_PUBLIC_KEY=age1looksfinebutchecksumiswrong\n",
        encoding="utf-8",
    )
    (workspace.root / "age-recipient.txt").unlink()
    env = dict(workspace.env)
    env.pop("BACKUP_AGE_RECIPIENT_FILE", None)
    env["BACKUP_ENCRYPTION"] = "auto"
    env["AGE_STRICT"] = "1"
    env["TMPDIR"] = str(workspace.tmp)
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode != 0
    assert "age rejected the configured recipient" in result.stderr
    assert "invalid checksum" in result.stderr  # age's reason survives
    assert "age1looksfinebutchecksumiswrong" not in result.stderr  # recipient masked
    assert not Path(env["STUB_LOG"]).exists()  # no docker call
    assert not (workspace.root / ".lock").exists()  # no lock, no dump
    assert _archives(workspace.root) == []
    assert not list(workspace.tmp.glob("pos-age-check-*"))  # temp cleaned up


def test_create_preflight_accepts_a_valid_recipient(workspace) -> None:
    workspace.config.write_text(
        "SECRET_KEY=test\nAGE_PUBLIC_KEY=age1strictvalidqqqqqqqqqqqqqqqqq\n",
        encoding="utf-8",
    )
    (workspace.root / "age-recipient.txt").unlink()
    env = dict(workspace.env)
    env.pop("BACKUP_AGE_RECIPIENT_FILE", None)
    env["BACKUP_ENCRYPTION"] = "auto"
    env["AGE_STRICT"] = "1"
    env["TMPDIR"] = str(workspace.tmp)
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode == 0, result.stderr
    assert len(_archives(workspace.root)) == 1
    assert not list(workspace.tmp.glob("pos-age-check-*"))


def test_create_fails_without_runtime_config(workspace) -> None:
    env = dict(workspace.env)
    env["BACKUP_CONFIG_FILE"] = str(workspace.tmp / "missing.env")
    result = _run(
        REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp
    )
    assert result.returncode != 0
    assert "runtime config not found" in result.stderr
    assert _archives(workspace.root) == []


def test_count_query_failure_aborts_and_publishes_nothing(workspace) -> None:
    env = dict(workspace.env)
    env["STUB_COUNTS_EXIT"] = "3"
    result = _run(
        REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp
    )
    assert result.returncode != 0
    assert "count query failed" in result.stderr
    assert _archives(workspace.root) == []


def test_failed_backup_keeps_last_good_archive(workspace) -> None:
    assert _create(workspace).returncode == 0
    good = _archives(workspace.root)[0]

    env = dict(workspace.env)
    env["STUB_COUNTS_EXIT"] = "3"
    failed = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert failed.returncode != 0

    assert _archives(workspace.root) == [good]
    check = _verify(workspace, str(good))
    assert check.returncode == 0, check.stdout + check.stderr


def _write_complete_set(
    daily: Path,
    base: str,
    *,
    payload: bytes | None = None,
    config: bytes = b"cfg",
    payload_checksum: bool = True,
    config_artifact: bool = True,
    config_checksum: bool = True,
    manifest: bool = True,
    created_at: str = "2024-01-01T00:00:00Z",
) -> Path:
    daily.mkdir(parents=True, exist_ok=True)
    payload = payload if payload is not None else f"payload-{base}".encode()
    archive = daily / f"{base}.tar.enc"
    config_file = daily / f"{base}.config.enc"
    archive.write_bytes(payload)
    if payload_checksum:
        (daily / f"{archive.name}.sha256").write_text(
            f"{_sha(payload)}  {archive.name}\n", encoding="utf-8"
        )
    if config_artifact:
        config_file.write_bytes(config)
    if config_checksum:
        (daily / f"{config_file.name}.sha256").write_text(
            f"{_sha(config)}  {config_file.name}\n", encoding="utf-8"
        )
    if manifest:
        sidecar = {
            "backup_version": 2,
            "created_at": created_at,
            "hostname": "testhost",
            "commit": "abc1234",
            "schema_version": 20261210120000,
            "uploads": {"file_count": 1, "byte_size": len(payload)},
            "counts": {"orders": 1},
            "payload": {
                "file": archive.name,
                "sha256": _sha(payload),
                "plain_sha256": "0" * 64,
                "byte_size": len(payload),
                "encryption": "age",
            },
            "config": {
                "file": config_file.name,
                "sha256": _sha(config),
                "plain_sha256": "0" * 64,
                "byte_size": len(config),
                "encryption": "age",
            },
        }
        (daily / f"{base}.manifest.json").write_text(
            json.dumps(sidecar), encoding="utf-8"
        )
    return archive


def _set_mtime(path: Path, day: int) -> None:
    stamp = datetime(2024, 1, day, tzinfo=timezone.utc).timestamp()
    os.utime(path, (stamp, stamp))


def _seed_archives(daily: Path, count: int, *, start_day: int = 1) -> list[Path]:
    seeded = []
    for day in range(start_day, start_day + count):
        base = f"pos-backup-testhost-202401{day:02d}T000000Z"
        archive = _write_complete_set(daily, base, created_at="2024-01-01T00:00:00Z")
        _set_mtime(archive, day)
        seeded.append(archive)
    return seeded


def test_prune_keeps_newest_and_never_deletes_unverified(workspace) -> None:
    daily = workspace.root / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    seeded = _seed_archives(daily, 3)
    unverified = daily / "pos-backup-testhost-20240199T000000Z.tar.enc"
    unverified.write_bytes(b"no checksum")

    result = _create(workspace, "--keep", "2")
    assert result.returncode == 0, result.stderr

    remaining = set(_archives(workspace.root))
    newest = sorted(remaining)[-1]
    assert newest.name.startswith("pos-backup-testhost-")
    assert seeded[0] not in remaining  # oldest verified pruned
    assert seeded[1] not in remaining  # next oldest verified pruned
    assert seeded[2] in remaining      # newest seeded archive kept
    assert unverified in remaining     # never prune what was not verified
    assert len(remaining) == 3


@pytest.mark.parametrize(
    "variant",
    ["payload_bytes", "missing_config", "config_checksum", "payload_checksum"],
)
def test_prune_does_not_count_an_incomplete_set(workspace, variant: str) -> None:
    daily = workspace.root / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    seeded = _seed_archives(daily, 3)
    oldest = seeded[0]
    base = oldest.name[: -len(".tar.enc")]

    if variant == "payload_bytes":
        oldest.write_bytes(b"tampered-payload")
    elif variant == "missing_config":
        (daily / f"{base}.config.enc").unlink()
    elif variant == "config_checksum":
        (daily / f"{base}.config.enc.sha256").write_text("0" * 64 + "\n", encoding="utf-8")
    elif variant == "payload_checksum":
        (daily / f"{oldest.name}.sha256").unlink()

    result = _create(workspace, "--keep", "2")
    assert result.returncode == 0, result.stderr

    remaining = set(_archives(workspace.root))
    # The broken set is never deleted; it also never counts toward the keep
    # limit, so the oldest *verified* set is pruned instead.
    assert oldest in remaining
    assert seeded[1] not in remaining
    assert seeded[2] in remaining


def test_prune_never_deletes_the_newest_verified_set(workspace) -> None:
    assert _create(workspace).returncode == 0
    first = _archives(workspace.root)[0]
    time.sleep(1.1)
    second = _create(workspace, "--keep", "0")
    assert second.returncode == 0, second.stderr

    remaining = set(_archives(workspace.root))
    newest = max(remaining, key=lambda p: p.stat().st_mtime)
    assert newest in remaining
    assert first not in remaining
    assert _verify(workspace, str(newest)).returncode == 0


def test_complete_set_cli_rejects_a_missing_config_artifact(workspace) -> None:
    daily = workspace.root / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    archive = _write_complete_set(daily, "pos-backup-testhost-20240101T000000Z")
    base = archive.name[: -len(".tar.enc")]

    def verify_cli() -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(REPO / "scripts" / "backup-set.py"), "verify", str(archive)],
            capture_output=True,
            text=True,
            env=workspace.env,
            cwd=str(workspace.tmp),
        )

    check = verify_cli()
    assert check.returncode == 0, check.stderr

    (daily / f"{base}.config.enc").unlink()
    check = verify_cli()
    assert check.returncode != 0
    assert "config artifact" in check.stderr


def _guard_repo(tmp_path: Path) -> tuple[Path, dict, Path]:
    guard = tmp_path / "guard"
    (guard / "scripts").mkdir(parents=True)
    shutil.copy(
        REPO / "scripts" / "reset-demo-data-on-server.sh",
        guard / "scripts" / "reset-demo-data-on-server.sh",
    )
    result_src = tmp_path / "result.json"
    result_src.write_text(
        json.dumps({"archive": "/fake/pos-backup-guard.tar.enc"}), encoding="utf-8"
    )

    bin_dir = tmp_path / "guard-bin"
    bin_dir.mkdir()
    _stub(bin_dir / "docker", GUARD_DOCKER_STUB)
    _stub(guard / "scripts" / "backup-create.sh", GUARD_CREATE_STUB)
    _stub(guard / "scripts" / "backup-verify.sh", GUARD_VERIFY_STUB)

    log = tmp_path / "guard.log"
    env = dict(os.environ)
    env.update(
        {
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "GUARD_LOG": str(log),
            "GUARD_RESULT_SRC": str(result_src),
        }
    )
    return guard, env, log


def _read_log(log: Path) -> str:
    return log.read_text(encoding="utf-8") if log.exists() else ""


def test_reset_guard_blocks_when_backup_creation_fails(tmp_path: Path) -> None:
    guard, env, log = _guard_repo(tmp_path)
    env["GUARD_CREATE_EXIT"] = "1"
    result = _run(
        guard / "scripts" / "reset-demo-data-on-server.sh", env=env, cwd=tmp_path
    )
    assert result.returncode != 0
    assert "reset_demo_data" not in _read_log(log)


def test_reset_guard_blocks_when_verification_fails(tmp_path: Path) -> None:
    guard, env, log = _guard_repo(tmp_path)
    env["GUARD_VERIFY_EXIT"] = "1"
    result = _run(
        guard / "scripts" / "reset-demo-data-on-server.sh", env=env, cwd=tmp_path
    )
    assert result.returncode != 0
    text = _read_log(log)
    assert "verify /fake/pos-backup-guard.tar.enc" in text
    assert "reset_demo_data" not in text


def test_reset_guard_resets_only_after_verifying_the_same_archive(tmp_path: Path) -> None:
    guard, env, log = _guard_repo(tmp_path)
    result = _run(
        guard / "scripts" / "reset-demo-data-on-server.sh", env=env, cwd=tmp_path
    )
    assert result.returncode == 0, result.stderr
    lines = _read_log(log).splitlines()
    verify_index = next(i for i, line in enumerate(lines) if line.startswith("verify "))
    reset_index = next(i for i, line in enumerate(lines) if "reset_demo_data" in line)
    assert verify_index < reset_index
    assert lines[verify_index] == "verify /fake/pos-backup-guard.tar.enc"


def test_reset_guard_can_require_full_verification(tmp_path: Path) -> None:
    guard, env, log = _guard_repo(tmp_path)
    env["BACKUP_GUARD_FULL"] = "1"
    result = _run(
        guard / "scripts" / "reset-demo-data-on-server.sh", env=env, cwd=tmp_path
    )
    assert result.returncode == 0, result.stderr
    assert "verify --full /fake/pos-backup-guard.tar.enc" in _read_log(log)


# ---------------------------------------------------------------------------
# M10.1.2 pre-deploy backup: encrypted set + verification, never plaintext SQL.
# ---------------------------------------------------------------------------


def _deploy_repo(
    tmp_path: Path, *, db_up: bool = True, existing_archive: bool = False
) -> tuple[Path, dict, Path, Path]:
    guard = tmp_path / "deploy"
    (guard / "scripts").mkdir(parents=True)
    shutil.copy(REPO / "scripts" / "deploy-backup.sh", guard / "scripts" / "deploy-backup.sh")
    shutil.copy(
        REPO / "scripts" / "backup-permissions.sh",
        guard / "scripts" / "backup-permissions.sh",
    )

    root = tmp_path / "backups"
    root.mkdir()
    archive = root / "pos-backup-old.tar.enc"
    if existing_archive:
        archive.write_bytes(b"old set")

    result_src = tmp_path / "result.json"
    result_src.write_text(
        json.dumps({"archive": str(archive)}), encoding="utf-8"
    )

    _stub(guard / "scripts" / "backup-create.sh", DEPLOY_CREATE_STUB)
    _stub(guard / "scripts" / "backup-verify.sh", GUARD_VERIFY_STUB)

    bin_dir = tmp_path / "deploy-bin"
    bin_dir.mkdir()
    _stub(bin_dir / "docker", DEPLOY_DB_STUB)

    log = tmp_path / "deploy.log"
    env = dict(os.environ)
    env.update(
        {
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "BACKUP_ROOT": str(root),
            "GUARD_LOG": str(log),
            "GUARD_RESULT_SRC": str(result_src),
            "DEPLOY_COMPOSE_OPTS": "--env-file config.env -f docker-compose.yml",
            "STUB_RUNNING": "1" if db_up else "0",
        }
    )
    return guard, env, log, root


def _deploy(guard: Path, env: dict, tmp_path: Path):
    return _run(guard / "scripts" / "deploy-backup.sh", env=env, cwd=tmp_path)


def test_deploy_creates_and_verifies_the_encrypted_set(tmp_path: Path) -> None:
    guard, env, log, root = _deploy_repo(tmp_path)
    result = _deploy(guard, env, tmp_path)
    assert result.returncode == 0, result.stderr
    lines = _read_log(log).splitlines()
    assert "create" in lines
    assert any(line.startswith("verify ") for line in lines)
    assert list(root.glob("*.sql")) == []


def test_deploy_aborts_when_backup_creation_fails(tmp_path: Path) -> None:
    guard, env, log, root = _deploy_repo(tmp_path)
    env["GUARD_CREATE_EXIT"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert "verify " not in _read_log(log)
    assert list(root.glob("*.sql")) == []


def test_deploy_aborts_when_verification_fails(tmp_path: Path) -> None:
    guard, env, log, root = _deploy_repo(tmp_path)
    env["GUARD_VERIFY_EXIT"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert any(line.startswith("verify ") for line in _read_log(log).splitlines())
    assert list(root.glob("*.sql")) == []


def test_deploy_allows_a_virgin_install(tmp_path: Path) -> None:
    guard, env, log, _ = _deploy_repo(tmp_path, db_up=False)
    result = _deploy(guard, env, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Virgin database" in result.stdout
    assert "create" not in _read_log(log).splitlines()


def test_deploy_refuses_when_stopped_container_exists(tmp_path: Path) -> None:
    """A stopped database container means existing data; must not deploy without backup."""
    guard, env, log, _ = _deploy_repo(tmp_path, db_up=False)
    # The stub returns "dbcontainer" for "ps -q db" but we need "ps -a -q db" to also return it
    env["STUB_DB_STOPPED"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert "existing database detected" in result.stderr
    assert "refusing to deploy" in result.stderr


def test_deploy_refuses_when_data_volume_exists(tmp_path: Path) -> None:
    """A PostgreSQL data volume means existing data; must not deploy without backup."""
    guard, env, log, _ = _deploy_repo(tmp_path, db_up=False)
    env["STUB_VOLUME_EXISTS"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert "existing database detected" in result.stderr
    assert "refusing to deploy" in result.stderr


def test_deploy_fails_closed_when_docker_daemon_is_unavailable(tmp_path: Path) -> None:
    guard, env, log, _ = _deploy_repo(tmp_path, db_up=False)
    env["STUB_DAEMON_DOWN"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert "could not establish the database state" in result.stderr
    assert "create" not in _read_log(log).splitlines()


def test_deploy_fails_closed_when_compose_config_is_invalid(tmp_path: Path) -> None:
    guard, env, log, _ = _deploy_repo(tmp_path, db_up=False)
    env["STUB_CONFIG_FAIL"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert "could not establish the database state" in result.stderr


def test_deploy_fails_closed_when_ps_query_fails(tmp_path: Path) -> None:
    guard, env, log, _ = _deploy_repo(tmp_path, db_up=False)
    env["STUB_PS_FAIL"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert "could not establish the database state" in result.stderr


def test_deploy_fails_closed_when_ps_a_query_fails(tmp_path: Path) -> None:
    guard, env, log, _ = _deploy_repo(tmp_path, db_up=False)
    env["STUB_PSA_FAIL"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert "could not establish the database state" in result.stderr


def test_deploy_fails_closed_when_volume_query_fails(tmp_path: Path) -> None:
    guard, env, log, _ = _deploy_repo(tmp_path, db_up=False)
    env["STUB_VOLUME_FAIL"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert "could not establish the database state" in result.stderr


def test_deploy_fails_closed_on_ambiguous_compose_output(tmp_path: Path) -> None:
    guard, env, log, _ = _deploy_repo(tmp_path, db_up=False)
    env["STUB_JSON_GARBAGE"] = "1"
    result = _deploy(guard, env, tmp_path)
    assert result.returncode != 0
    assert "could not establish the database state" in result.stderr


def test_deploy_result_file_reports_the_verified_archive(tmp_path: Path) -> None:
    guard, env, log, root = _deploy_repo(tmp_path)
    result_path = tmp_path / "deploy-result.json"
    result = _run(
        guard / "scripts" / "deploy-backup.sh",
        "--result-file",
        str(result_path),
        env=env,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result_path.read_text(encoding="utf-8"))["archive"] == str(
        root / "pos-backup-old.tar.enc"
    )
    assert any(line.startswith("verify ") for line in _read_log(log).splitlines())


# ---------------------------------------------------------------------------
# M10.1.4 pre-update backup step (scripts/update-backup.sh)
# ---------------------------------------------------------------------------

UPDATE_BACKUP_STUB = """#!/usr/bin/env bash
set -eu
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    --result-file) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
if [ "${STUB_PROGRESS:-0}" -eq 1 ]; then
  echo "Database state: RUNNING"
  echo "Creating encrypted pre-deploy backup under /somewhere"
fi
[ "${STUB_DEPLOY_EXIT:-0}" -eq 0 ] || exit "${STUB_DEPLOY_EXIT}"
printf '{"archive":"%s"}\\n' "$STUB_ARCHIVE" > "$out"
"""


def _update_repo(tmp_path: Path, *, legacy: bool = True, fail: bool = False):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(
        REPO / "scripts" / "update-backup.sh", repo / "scripts" / "update-backup.sh"
    )
    shutil.copy(
        REPO / "scripts" / "backup-permissions.sh",
        repo / "scripts" / "backup-permissions.sh",
    )
    (repo / "config.env").write_text("DOCKER_GID=1000\n", encoding="utf-8")
    # Old layout: backups/ exists, backups/daily/ does not.
    backups = repo / "backups"
    backups.mkdir()
    if legacy:
        (backups / "pos_pre_update_20230101_000000_abc.sql").write_text(
            "-- plaintext", encoding="utf-8"
        )
    archive = backups / "daily" / "pos-backup-h-20240101T000000Z.tar.enc"
    (repo / "scripts" / "deploy-backup.sh").write_text(
        UPDATE_BACKUP_STUB, encoding="utf-8"
    )
    (repo / "scripts" / "deploy-backup.sh").chmod(0o755)
    env = dict(os.environ)
    env.update(
        {
            "STUB_ARCHIVE": str(archive),
            "BACKUP_ROOT": str(backups),
            "BACKUP_CONFIG_FILE": str(repo / "config.env"),
        }
    )
    if fail:
        env["STUB_DEPLOY_EXIT"] = "1"
    return repo, env, archive


def test_update_backup_creates_daily_and_reports_the_exact_archive(tmp_path: Path) -> None:
    repo, env, archive = _update_repo(tmp_path)
    result = _run(repo / "scripts" / "update-backup.sh", env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert (repo / "backups" / "daily").is_dir()
    assert result.stdout.strip() == str(archive)


def test_update_backup_reports_legacy_plaintext_files(tmp_path: Path) -> None:
    repo, env, _ = _update_repo(tmp_path)
    result = _run(repo / "scripts" / "update-backup.sh", env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "legacy plaintext" in result.stderr
    assert (repo / "backups" / "pos_pre_update_20230101_000000_abc.sql").exists()


def test_update_backup_stdout_is_only_the_archive_path(tmp_path: Path) -> None:
    """Child progress must not contaminate the captured archive path."""
    repo, env, archive = _update_repo(tmp_path)
    env["STUB_PROGRESS"] = "1"
    result = _run(repo / "scripts" / "update-backup.sh", env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{archive}\n"
    assert "Database state: RUNNING" in result.stderr
    assert "Creating encrypted pre-deploy backup" in result.stderr


def test_update_backup_fails_without_emitting_an_archive(tmp_path: Path) -> None:
    repo, env, _ = _update_repo(tmp_path)
    env["STUB_PROGRESS"] = "1"
    env["STUB_DEPLOY_EXIT"] = "1"
    result = _run(repo / "scripts" / "update-backup.sh", env=env, cwd=tmp_path)
    assert result.returncode != 0
    assert result.stdout.strip() == ""
    assert "pre-update backup failed" in result.stderr


def test_update_backup_aborts_when_backup_creation_fails(tmp_path: Path) -> None:
    repo, env, _ = _update_repo(tmp_path, fail=True)
    result = _run(repo / "scripts" / "update-backup.sh", env=env, cwd=tmp_path)
    assert result.returncode != 0
    assert result.stdout.strip() == ""


# ---------------------------------------------------------------------------
# M10.1.2 recorded-commit worktree
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _worktree_repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "source"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@local.test")
    _git(repo, "config", "user.name", "Test")
    (repo / "version.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "version.txt")
    _git(repo, "commit", "-q", "-m", "one")
    first = _git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "version.txt").write_text("two\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "two")
    return repo, first, _git(repo, "rev-parse", "HEAD").stdout.strip()


requires_git = pytest.mark.skipif(
    shutil.which("git") is None, reason="git is required for worktree tests"
)


@requires_git
def test_worktree_uses_the_recorded_commit_without_touching_checkout(tmp_path: Path) -> None:
    repo, first, current = _worktree_repo(tmp_path)
    dest = tmp_path / "worktree"
    result = _run(
        REPO / "scripts" / "git-worktree-at-commit.sh",
        str(repo),
        first[:7],
        str(dest),
        env=dict(os.environ),
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == first
    assert (dest / "version.txt").read_text(encoding="utf-8") == "one\n"
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == current


@requires_git
def test_worktree_fails_closed_for_an_unavailable_commit(tmp_path: Path) -> None:
    repo, _, _ = _worktree_repo(tmp_path)
    dest = tmp_path / "worktree"
    result = _run(
        REPO / "scripts" / "git-worktree-at-commit.sh",
        str(repo),
        "0" * 40,
        str(dest),
        env=dict(os.environ),
        cwd=tmp_path,
    )
    assert result.returncode != 0
    assert "unavailable" in result.stderr
    assert not dest.exists()


# ---------------------------------------------------------------------------
# M10.1.2 Linux permission policy
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "linux", reason="Linux ownership policy")
def test_permission_policy_is_group_read_only(tmp_path: Path) -> None:
    root = tmp_path / "backups"
    daily = root / "daily"
    daily.mkdir(parents=True)
    artifact = daily / "pos-backup-testhost-20240101T000000Z.tar.enc"
    artifact.write_bytes(b"payload")

    env = dict(os.environ)
    env["BACKUP_GROUP_GID"] = str(os.getgid())
    permissions = REPO / "scripts" / "backup-permissions.sh"
    script = (
        f'source "{permissions}"\n'
        f'backup_apply_dir_policy "{root}" "{daily}"\n'
        f'backup_apply_artifact_policy "{artifact}"\n'
    )
    result = subprocess.run(
        [BASH, "-c", script], capture_output=True, text=True, env=env
    )
    assert result.returncode == 0, result.stderr

    root_mode = root.stat().st_mode & 0o7777
    daily_mode = daily.stat().st_mode & 0o7777
    file_mode = artifact.stat().st_mode & 0o7777
    assert root_mode == 0o2750
    assert daily_mode == 0o2750
    assert file_mode == 0o640
    assert file_mode & 0o040 == 0o040  # group can read (backend status)
    assert file_mode & 0o020 == 0  # group can never write
    assert root_mode & 0o2000 == 0o2000  # setgid: new artifacts inherit the group


@pytest.mark.skipif(sys.platform != "linux", reason="Linux ownership policy")
def test_linux_acceptance_backend_uid_can_read_not_write(tmp_path: Path) -> None:
    """Test that the actual backend UID/GID (1000:1000) can read but not write backups."""
    import pwd
    import grp

    root = tmp_path / "backups"
    daily = root / "daily"
    daily.mkdir(parents=True)
    artifact = daily / "pos-backup-testhost-20240101T000000Z.tar.enc"
    artifact.write_bytes(b"payload-bytes" * 1024)

    # Apply the permission policy
    env = dict(os.environ)
    env["BACKUP_GROUP_GID"] = "1000"
    permissions = REPO / "scripts" / "backup-permissions.sh"
    script = (
        f'source "{permissions}"\n'
        f'backup_apply_dir_policy "{root}" "{daily}"\n'
        f'backup_apply_artifact_policy "{artifact}"\n'
    )
    result = subprocess.run(
        [BASH, "-c", script], capture_output=True, text=True, env=env
    )
    assert result.returncode == 0, result.stderr

    # Verify mode bits
    root_mode = root.stat().st_mode & 0o7777
    daily_mode = daily.stat().st_mode & 0o7777
    file_mode = artifact.stat().st_mode & 0o7777
    assert root_mode == 0o2750
    assert daily_mode == 0o2750
    assert file_mode == 0o640

    # Test read access as uid 1000 (backend user)
    # Use sudo if available, otherwise skip this specific check
    try:
        result = subprocess.run(
            ["sudo", "-u", "#1000", "cat", str(artifact)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"backend uid 1000 cannot read artifact: {result.stderr}"
    except FileNotFoundError:
        pytest.skip("sudo not available, cannot test effective UID access")

    # Test write denied as uid 1000
    result = subprocess.run(
        ["sudo", "-u", "#1000", "sh", "-c", f"echo test > {artifact}"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, "backend uid 1000 should not be able to write artifact"

    # Test delete denied as uid 1000
    result = subprocess.run(
        ["sudo", "-u", "#1000", "rm", str(artifact)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, "backend uid 1000 should not be able to delete artifact"

    # Test private key inaccessible
    key_dir = tmp_path / "keys"
    key_dir.mkdir()
    key_file = key_dir / "age-identity.txt"
    key_file.write_text("AGE-SECRET-KEY\n")
    key_file.chmod(0o600)
    key_file.chown(0, 0)

    result = subprocess.run(
        ["sudo", "-u", "#1000", "cat", str(key_file)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, "backend uid 1000 should not be able to read private key"


# ---------------------------------------------------------------------------
# M10.4a restore drill: it must fail closed before touching Docker.
# ---------------------------------------------------------------------------


def _drill(workspace, *args, env=None):
    return _run(
        REPO / "scripts" / "backup-restore-drill.sh",
        *args,
        env=env or workspace.env,
        cwd=workspace.tmp,
    )


def _docker_log(workspace) -> str:
    path = Path(workspace.env["STUB_LOG"])
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_drill_help_lists_the_isolation_boundary(workspace) -> None:
    result = _drill(workspace, "--help")
    assert result.returncode == 0, result.stderr
    assert "isolated restore drill" in result.stdout
    assert "Safety boundary" in result.stdout


def test_drill_refuses_an_empty_backup_root(workspace) -> None:
    empty = workspace.tmp / "empty-root"
    empty.mkdir()
    result = _drill(workspace, "--root", str(empty))
    assert result.returncode != 0
    assert "no archives" in result.stderr
    assert "docker run" not in _docker_log(workspace)


def test_drill_refuses_a_tampered_archive_before_creating_scratch_resources(workspace) -> None:
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]
    archive.write_bytes(archive.read_bytes() + b"tampered")

    result = _drill(workspace, "--root", str(workspace.root), archive.name)
    assert result.returncode != 0
    assert "payload sha256 does not match" in (result.stdout + result.stderr)
    log = _docker_log(workspace)
    assert "docker run" not in log
    assert "network create" not in log


def test_drill_refuses_full_verification_without_the_private_key(workspace) -> None:
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]
    env = dict(workspace.env)
    env["BACKUP_AGE_IDENTITY_FILE"] = str(workspace.tmp / "missing-identity.txt")

    result = _drill(workspace, "--root", str(workspace.root), archive.name, env=env)
    assert result.returncode != 0
    assert "identity missing" in (result.stdout + result.stderr)
    assert "docker run" not in _docker_log(workspace)


def test_drill_fails_when_the_recorded_commit_is_unavailable(workspace) -> None:
    """A drill must never fall back to the current checkout's source."""
    assert _create(workspace).returncode == 0
    archive = _archives(workspace.root)[0]

    stub_dir = workspace.tmp / "no-git-bin"
    stub_dir.mkdir()
    _stub(stub_dir / "git", "#!/usr/bin/env bash\nexit 128\n")
    env = dict(workspace.env)
    env["PATH"] = str(stub_dir) + os.pathsep + env["PATH"]

    result = _drill(workspace, "--root", str(workspace.root), archive.name, env=env)
    assert result.returncode != 0
    assert "recorded commit is unavailable" in (result.stdout + result.stderr)
    log = _docker_log(workspace)
    assert "docker build" not in log
    assert "docker run" not in log


def test_drill_reconciles_timings_against_the_total() -> None:
    body = (REPO / "scripts" / "backup-restore-drill.sh").read_text(encoding="utf-8")
    assert '[[ "$CATEGORIES" -le "$MS_TOTAL" ]]' in body
    assert "MS_OTHER=$(( MS_TOTAL - CATEGORIES ))" in body
    assert "reconciliation:" in body
# ---------------------------------------------------------------------------
# M10.2a disk-space preflight (scripts/backup-preflight.sh)
# ---------------------------------------------------------------------------


def _preflight(workspace, **overrides):
    env = dict(workspace.env)
    env.update(overrides)
    return _run(REPO / "scripts" / "backup-preflight.sh", env=env, cwd=workspace.tmp)


def test_preflight_help_prints_the_whole_header(workspace) -> None:
    """The header documents the model; a truncated help hid it (blank comment line)."""
    result = _run(
        REPO / "scripts" / "backup-preflight.sh", "--help", env=workspace.env, cwd=workspace.tmp
    )
    assert result.returncode == 0, result.stderr
    assert "peak  = 3 x D_est + 2 x Utar + Udisk + K" in result.stdout
    assert "BACKUP_STAGING_DIR" in result.stdout
    assert "--stage-check" in result.stdout


def _create_refused_by_preflight(workspace):
    env = dict(workspace.env)
    env["BACKUP_MIN_FREE_BYTES"] = "1000000000000"  # 1 TB reserve: cannot fit
    return env, _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)


def test_preflight_passes_with_sufficient_space(workspace) -> None:
    result = _preflight(workspace)
    assert result.returncode == 0, result.stderr
    assert "preflight: OK" in result.stdout
    for label in ("available", "estimated", "reserve", "safe"):
        assert f"preflight: {label}" in result.stdout


def test_preflight_refuses_before_any_docker_when_space_is_insufficient(workspace) -> None:
    env, result = _create_refused_by_preflight(workspace)
    assert result.returncode != 0
    assert "insufficient free space" in result.stderr
    assert not Path(env["STUB_LOG"]).exists()  # no docker/database call at all


def test_preflight_refuses_unusable_destination(workspace) -> None:
    blocker = workspace.tmp / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    result = _preflight(workspace, BACKUP_ROOT=str(blocker / "backups"))
    assert result.returncode != 0
    assert "cannot create backup destination" in result.stderr


def test_preflight_fails_closed_when_capacity_is_unknown(workspace) -> None:
    _stub(workspace.tmp / "bin" / "df", "#!/usr/bin/env bash\necho 'df: cannot read' >&2\nexit 1\n")
    result = _preflight(workspace)
    assert result.returncode != 0
    assert "cannot determine free space" in result.stderr


def test_preflight_fails_closed_when_database_size_is_unknown(workspace) -> None:
    result = _preflight(workspace, STUB_DB_SIZE_EXIT="1")
    assert result.returncode != 0
    assert "cannot determine database size" in result.stderr


def test_preflight_refuses_staging_on_a_different_filesystem(workspace) -> None:
    staging = workspace.tmp / "staging"
    staging.mkdir()
    _stub(
        workspace.tmp / "bin" / "stat",
        "#!/usr/bin/env bash\ncase \"$*\" in\n  */staging*) echo 2 ;;\n  *) echo 1 ;;\nesac\n",
    )
    result = _preflight(workspace, BACKUP_STAGING_DIR=str(staging))
    assert result.returncode != 0
    assert "different filesystems" in result.stderr


def test_preflight_ignores_unverified_leftovers_and_keeps_them(workspace) -> None:
    """A failed older run's leftovers must not block backups and must not vanish."""
    daily = workspace.root / "daily"
    seeded = _write_complete_set(daily, "pos-backup-testhost-20240101T000000Z")
    leftover = daily / "pos-backup-testhost-20240199T000000Z.tar.enc"
    leftover.write_bytes(b"no checksum")
    result = _preflight(workspace)
    assert result.returncode == 0, result.stderr
    assert seeded.exists() and leftover.exists()


def test_failed_preflight_leaves_no_lock_and_publishes_nothing(workspace) -> None:
    _, result = _create_refused_by_preflight(workspace)
    assert result.returncode != 0
    assert not (workspace.root / ".lock").exists()
    assert _archives(workspace.root) == []
    assert not list(workspace.root.glob(".staging-*"))
    assert not list(workspace.root.rglob(".preflight-probe*"))


def test_failed_preflight_keeps_the_existing_verified_set_byte_for_byte(workspace) -> None:
    daily = workspace.root / "daily"
    _write_complete_set(daily, "pos-backup-testhost-20240101T000000Z")
    before = {path.name: path.read_bytes() for path in daily.iterdir()}
    _, result = _create_refused_by_preflight(workspace)
    assert result.returncode != 0
    assert {path.name: path.read_bytes() for path in daily.iterdir()} == before


def test_successful_preflight_keeps_the_five_artifact_flow(workspace) -> None:
    result = _create(workspace)
    assert result.returncode == 0, result.stderr
    assert "preflight: OK" in result.stdout
    archives = _archives(workspace.root)
    assert len(archives) == 1
    check = _verify(workspace, str(archives[0]))
    assert check.returncode == 0, check.stdout + check.stderr
    naming = [path.name for path in archives[0].parent.iterdir()]
    assert len(naming) == 5
    assert sum(name.endswith(".manifest.json") for name in naming) == 1
def test_backup_create_runs_preflight_before_the_lock() -> None:
    """The canonical path (deploy/update/scheduled all end here) cannot skip it."""
    body = (REPO / "scripts" / "backup-create.sh").read_text(encoding="utf-8")
    preflight = body.index('"$PREFLIGHT"')
    lock = body.index('mkdir "$LOCK_DIR"')
    dump = body.index("pg_dump -U")
    assert preflight < lock < dump


def test_update_and_deploy_paths_reach_the_preflight() -> None:
    deploy = (REPO / "scripts" / "deploy-backup.sh").read_text(encoding="utf-8")
    update = (REPO / "scripts" / "update-backup.sh").read_text(encoding="utf-8")
    assert '"$CREATE"' in deploy
    assert '"$DEPLOY_BACKUP"' in update
# ---------------------------------------------------------------------------
# M10.2a.1 peak-storage correction (3 x (dump + uploads) + 2 MiB)
# ---------------------------------------------------------------------------


def _estimated(stdout: str) -> int:
    for line in stdout.splitlines():
        if line.startswith("preflight: estimated "):
            return int(line.split()[2])
    raise AssertionError(f"no preflight estimate in output:\n{stdout}")


def _du(path: Path) -> int:
    done = subprocess.run(["du", "-sb", str(path)], capture_output=True, text=True, check=True)
    return int(done.stdout.split()[0])


def _disk_bytes(path: Path) -> int:
    done = subprocess.run(
        ["du", "-s", "--block-size=1", str(path)], capture_output=True, text=True, check=True
    )
    return int(done.stdout.split()[0])


def _tar_bytes(path: Path) -> int:
    done = subprocess.run(
        ["tar", "-C", str(path.parent), "-cf", "-", path.name], capture_output=True, check=True
    )
    return len(done.stdout)


def _peak(path: Path) -> int:
    return max(int(line) for line in path.read_text(encoding="utf-8").split())


def test_preflight_refuses_a_large_database_before_the_dump(workspace) -> None:
    """No previous archive, a database far larger than the disk: refuse, no dump."""
    env = dict(workspace.env)
    env["STUB_DB_BYTES"] = str(10**12)
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode != 0
    assert "insufficient free space" in result.stderr
    log = Path(env["STUB_LOG"]).read_text(encoding="utf-8")
    assert "pg_database_size" in log  # the read-only size query is allowed
    assert "pg_dump" not in log  # the dump is not
    assert _archives(workspace.root) == []
    assert not (workspace.root / ".lock").exists()


def test_preflight_does_not_trust_a_small_previous_archive(workspace) -> None:
    """An encrypted archive size is not a bound on the next dump (it compresses)."""
    daily = workspace.root / "daily"
    seeded = _write_complete_set(
        daily, "pos-backup-testhost-20240101T000000Z", payload=b"tiny"
    )
    result = _preflight(workspace, STUB_DB_BYTES=str(10**12))
    assert result.returncode != 0
    assert "insufficient free space" in result.stderr
    assert _du(seeded) < 10**6  # the archive really is small
    assert seeded.exists() and seeded.parent == daily  # and it was left alone


def test_preflight_estimates_three_coexisting_copies_plus_allowance(workspace) -> None:
    uploads = Path(workspace.env["BACKUP_UPLOADS_DIR"])
    (uploads / "big.bin").write_bytes(b"u" * (3 << 20))
    db = 2 << 20
    result = _preflight(workspace, STUB_DB_BYTES=str(db))
    assert result.returncode == 0, result.stderr
    expected = (
        3 * (db + db * 25 // 100)
        + 2 * _tar_bytes(uploads)
        + _disk_bytes(uploads)
        + (2 << 20)
    )
    assert _estimated(result.stdout) == expected


def test_preflight_estimate_covers_the_measured_staging_peak(workspace) -> None:
    """The estimate must exceed the real peak of payload + plaintext tar + ciphertext."""
    uploads = Path(workspace.env["BACKUP_UPLOADS_DIR"])
    (uploads / "big.bin").write_bytes(b"u" * (1 << 20))
    dump = b"PGDMP" + b"x" * (4 << 20)
    Path(workspace.env["STUB_DUMP"]).write_bytes(dump)
    peak_log = workspace.tmp / "peak.txt"
    env = dict(workspace.env)
    env["STUB_DB_BYTES"] = str(len(dump))
    env["STUB_PEAK_LOG"] = str(peak_log)
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode == 0, result.stderr
    peak = _peak(peak_log)
    estimate = _estimated(result.stdout)
    assert peak >= 2 * (len(dump) + _du(uploads))  # the copies really coexist
    assert peak <= estimate  # the preflight refuses a disk smaller than that peak
    assert len(_archives(workspace.root)) == 1


def test_preflight_refuses_an_unwritable_staging_directory(workspace) -> None:
    proc = Path("/proc/1")
    if not proc.is_dir():
        pytest.skip("/proc/1 is not available to simulate an unwritable directory")
    result = _preflight(workspace, BACKUP_STAGING_DIR=str(proc))
    assert result.returncode != 0
    assert "staging directory is not writable" in result.stderr


def test_preflight_refuses_a_missing_staging_directory(workspace) -> None:
    result = _preflight(workspace, BACKUP_STAGING_DIR=str(workspace.tmp / "nope"))
    assert result.returncode != 0
    assert "staging directory does not exist" in result.stderr


def test_preflight_refuses_a_missing_uploads_directory(workspace) -> None:
    result = _preflight(workspace, BACKUP_UPLOADS_DIR=str(workspace.tmp / "no-uploads"))
    assert result.returncode != 0
    assert "uploads directory is missing" in result.stderr


def test_preflight_fails_closed_when_uploads_size_is_unknown(workspace) -> None:
    _stub(workspace.tmp / "bin" / "du", "#!/usr/bin/env bash\nexit 1\n")
    result = _preflight(workspace)
    assert result.returncode != 0
    assert "cannot determine uploads size" in result.stderr


def test_preflight_fails_closed_when_staging_stat_fails(workspace) -> None:
    _stub(workspace.tmp / "bin" / "stat", "#!/usr/bin/env bash\nexit 1\n")
    result = _preflight(workspace)
    assert result.returncode != 0
    assert "cannot determine filesystem" in result.stderr


def test_create_stages_where_the_preflight_checked(workspace) -> None:
    """A custom staging dir is used for real, not just checked by the preflight."""
    staging = workspace.tmp / "staging"
    staging.mkdir()
    env = dict(workspace.env)
    env["BACKUP_STAGING_DIR"] = str(staging)
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode == 0, result.stderr
    assert list(staging.glob(".staging-*")) == []  # cleaned up
    assert not list(workspace.root.glob(".staging-*"))  # nothing leaked to the root
    assert len(_archives(workspace.root)) == 1
# ---------------------------------------------------------------------------
# M10.2a.2 uploads archive overhead, inodes and post-capture re-check
# ---------------------------------------------------------------------------

DF_LOW_INODES_STUB = """#!/usr/bin/env bash
case "$*" in
  *-Pi*) echo "Filesystem Inodes IUsed IFree IUse% Mounted on"
        echo "/dev/x 1000 990 10 99% /" ;;
  *) exec /usr/bin/df "$@" ;;
esac
"""

DF_NO_INODE_DATA_STUB = """#!/usr/bin/env bash
case "$*" in
  *-Pi*) echo "Filesystem Inodes IUsed IFree IUse% Mounted on"
        echo "C: - - - - /c" ;;
  *) exec /usr/bin/df "$@" ;;
esac
"""

# Real df for the two preflight reads, a nearly full disk for the post-capture
# re-check: exactly the "uploads grew after the preflight" race.
DF_TIGHT_AFTER_PREFLIGHT_STUB = """#!/usr/bin/env bash
case "$*" in
  *-Pi*) exec /usr/bin/df "$@" ;;
esac
n=0
if [ -f "$DF_COUNTER" ]; then n="$(cat "$DF_COUNTER")"; fi
n=$(( n + 1 ))
printf '%s\\n' "$n" > "$DF_COUNTER"
if [ "$n" -le 2 ]; then exec /usr/bin/df "$@"; fi
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/x 1000000 999000 1000 99% /"
"""

TAR_WRITE_FAILURE_STUB = """#!/usr/bin/env bash
case "$*" in
  *"-cf -"*) exec /usr/bin/tar "$@" ;;
  *) echo "tar: write error: No space left on device" >&2; exit 1 ;;
esac
"""


def _entries(path: Path) -> int:
    return len(list(path.rglob("*")))


def _reported_entries(stdout: str) -> int:
    for line in stdout.splitlines():
        if line.startswith("preflight: uploads "):
            return int(line.split()[9])
    raise AssertionError(f"no uploads line in output:\n{stdout}")


def _tiny_tree(uploads: Path, count: int, folder: str = "tiny") -> Path:
    folder_path = uploads / folder
    folder_path.mkdir()
    for index in range(count):
        (folder_path / f"f{index}.bin").write_bytes(b"x")
    return folder_path


def _expected_estimate(db: int, uploads: Path) -> int:
    return (
        3 * (db + db * 25 // 100)
        + 2 * _tar_bytes(uploads)
        + _disk_bytes(uploads)
        + (2 << 20)
    )


def test_preflight_counts_archive_overhead_for_many_tiny_files(workspace) -> None:
    uploads = Path(workspace.env["BACKUP_UPLOADS_DIR"])
    _tiny_tree(uploads, 2000)
    db = 1 << 20
    result = _preflight(workspace, STUB_DB_BYTES=str(db))
    assert result.returncode == 0, result.stderr
    assert _estimated(result.stdout) == _expected_estimate(db, uploads)
    # 512-byte header + 512-byte block per tiny file: real bytes `du -sb` cannot see.
    assert _tar_bytes(uploads) > _du(uploads) + 2000 * 512
    old_model = 3 * (db + db * 25 // 100 + _du(uploads)) + (2 << 20)
    assert _estimated(result.stdout) > old_model


def test_preflight_reports_the_entry_count_it_checked_for_inodes(workspace) -> None:
    uploads = Path(workspace.env["BACKUP_UPLOADS_DIR"])
    nested = uploads / "a" / "b" / "c"
    nested.mkdir(parents=True)
    (nested / "empty.bin").write_bytes(b"")
    (uploads / "empty-dir").mkdir()
    (uploads / "nested-file.bin").write_bytes(b"n")
    result = _preflight(workspace)
    assert result.returncode == 0, result.stderr
    assert _reported_entries(result.stdout) == _entries(uploads)
    assert _tar_bytes(uploads) > sum(p.stat().st_size for p in uploads.rglob("*") if p.is_file())


def test_preflight_estimate_covers_a_many_tiny_files_peak(workspace) -> None:
    """Tar headers are counted twice (plaintext tar + ciphertext), so the peak fits."""
    uploads = Path(workspace.env["BACKUP_UPLOADS_DIR"])
    _tiny_tree(uploads, 1500)
    dump = b"PGDMP" + b"x" * (2 << 20)
    Path(workspace.env["STUB_DUMP"]).write_bytes(dump)
    peak_log = workspace.tmp / "peak.txt"
    env = dict(workspace.env)
    env["STUB_DB_BYTES"] = str(len(dump))
    env["STUB_PEAK_LOG"] = str(peak_log)
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode == 0, result.stderr
    peak = _peak(peak_log)
    estimate = _estimated(result.stdout)
    assert peak > 3 * len(dump)  # payload + plaintext tar + ciphertext
    assert peak <= estimate
    check = _verify(workspace, str(_archives(workspace.root)[0]))
    assert check.returncode == 0, check.stdout + check.stderr


def test_preflight_estimate_covers_a_mixed_large_and_small_tree(workspace) -> None:
    uploads = Path(workspace.env["BACKUP_UPLOADS_DIR"])
    (uploads / "large.bin").write_bytes(b"L" * (2 << 20))
    _tiny_tree(uploads, 300, folder="many")
    dump = b"PGDMP" + b"x" * (1 << 20)
    Path(workspace.env["STUB_DUMP"]).write_bytes(dump)
    peak_log = workspace.tmp / "peak.txt"
    env = dict(workspace.env)
    env["STUB_DB_BYTES"] = str(len(dump))
    env["STUB_PEAK_LOG"] = str(peak_log)
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode == 0, result.stderr
    estimate = _estimated(result.stdout)
    assert estimate >= _expected_estimate(len(dump), uploads)
    assert _peak(peak_log) <= estimate


def test_preflight_refuses_when_free_inodes_are_insufficient(workspace) -> None:
    uploads = Path(workspace.env["BACKUP_UPLOADS_DIR"])
    for index in range(40):
        (uploads / f"i{index}.bin").write_bytes(b"x")
    _stub(workspace.tmp / "bin" / "df", DF_LOW_INODES_STUB)
    result = _preflight(workspace)
    assert result.returncode != 0
    assert "insufficient free inodes" in result.stderr
    assert not list(workspace.root.glob(".staging-*"))


def test_preflight_fails_closed_when_inode_count_is_unknown(workspace) -> None:
    _stub(workspace.tmp / "bin" / "df", DF_NO_INODE_DATA_STUB)
    result = _preflight(workspace)
    assert result.returncode != 0
    assert "cannot determine free inodes" in result.stderr


def test_preflight_fails_closed_when_the_archive_cannot_be_measured(workspace) -> None:
    _stub(workspace.tmp / "bin" / "tar", "#!/usr/bin/env bash\nexit 1\n")
    result = _preflight(workspace)
    assert result.returncode != 0
    assert "cannot measure the uploads archive" in result.stderr


def test_create_refuses_when_the_payload_outgrows_the_preflight(workspace) -> None:
    """Uploads can change between measurement and capture: re-check, publish nothing."""
    daily = workspace.root / "daily"
    seeded = _write_complete_set(daily, "pos-backup-testhost-20240101T000000Z")
    before = {path.name: path.read_bytes() for path in daily.iterdir()}
    _stub(workspace.tmp / "bin" / "df", DF_TIGHT_AFTER_PREFLIGHT_STUB)
    env = dict(workspace.env)
    env["DF_COUNTER"] = str(workspace.tmp / "df-count.txt")
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode != 0
    assert "staged payload no longer fits" in result.stderr
    assert "outgrew the estimate" in result.stderr
    assert not (workspace.root / ".lock").exists()
    assert not list(workspace.root.glob(".staging-*"))
    assert _archives(workspace.root) == [seeded]
    assert {path.name: path.read_bytes() for path in daily.iterdir()} == before


def test_create_write_failure_publishes_nothing_and_keeps_the_verified_set(workspace) -> None:
    daily = workspace.root / "daily"
    seeded = _write_complete_set(daily, "pos-backup-testhost-20240101T000000Z")
    before = {path.name: path.read_bytes() for path in daily.iterdir()}
    _stub(workspace.tmp / "bin" / "tar", TAR_WRITE_FAILURE_STUB)
    result = _create(workspace)
    assert result.returncode != 0
    assert "No space left on device" in result.stderr or "tar" in result.stderr
    assert not (workspace.root / ".lock").exists()
    assert not list(workspace.root.glob(".staging-*"))
    assert _archives(workspace.root) == [seeded]
    assert {path.name: path.read_bytes() for path in daily.iterdir()} == before


# ---------------------------------------------------------------------------
# M10.2a.3 post-capture tar-stream and inode revalidation
# ---------------------------------------------------------------------------

TarStub = """#!/usr/bin/env bash
case "$*" in
  *pg_dump.custom*) echo "tar: simulated staged tar failure" >&2; exit 2 ;;
  *) exec /usr/bin/tar "$@" ;;
esac
"""

DF_LIMIT_AFTER_PREFLIGHT_STUB = """#!/usr/bin/env bash
case "$*" in
  *-Pi*)
    echo "Filesystem Inodes IUsed IFree IUse% Mounted on"
    echo "/dev/x 1000000 0 1000000 1% /"
    exit 0 ;;
esac
n=0
if [ -f "$DF_COUNTER" ]; then n="$(cat "$DF_COUNTER")"; fi
n=$(( n + 1 ))
printf '%s\\n' "$n" > "$DF_COUNTER"
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
if [ "$n" -le 2 ]; then
    echo "/dev/x 1048576 0 1048575 0% /"
else
    echo "/dev/x 1048576 0 ${DF_LIMIT_BLOCKS} 0% /"
fi
"""

DF_AFTER_PREFLIGHT_INODES_STUB = """#!/usr/bin/env bash
case "$*" in
  *-Pi*)
    n=0
    if [ -f "$DF_COUNTER" ]; then n="$(cat "$DF_COUNTER")"; fi
    n=$(( n + 1 ))
    printf '%s\\n' "$n" > "$DF_COUNTER"
    echo "Filesystem Inodes IUsed IFree IUse% Mounted on"
    if [ "$n" -le 1 ]; then
        echo "/dev/x 1000000 0 1000000 1% /"
    else
        echo "/dev/x 1000000 0 ${DF_INODE_VALUE} 1% /"
    fi
    exit 0 ;;
  *) exec /usr/bin/df "$@" ;;
esac
"""

GROW_UPLOADS_SCRIPT = """#!/usr/bin/env python3
import os
import sys
from pathlib import Path

root = Path(sys.argv[1]) / "grown"
root.mkdir(parents=True, exist_ok=True)
data = b"x" * 4096
for index in range(int(os.environ["STUB_GROW_FILES"])):
    (root / f"g{index:04d}.bin").write_bytes(data)
"""


def _df_script(*, available: int | None = None, inodes: int | str | None = None) -> str:
    lines = ["#!/usr/bin/env bash", 'case "$*" in']
    if available is not None:
        assert available % 1024 == 0
        lines += [
            '  *-Pk*) echo "Filesystem 1024-blocks Used Available Capacity Mounted on"',
            f'         echo "/dev/x 99999999 0 {available // 1024} 0% /" ;;',
        ]
    if inodes is not None:
        lines += [
            '  *-Pi*) echo "Filesystem Inodes IUsed IFree IUse% Mounted on"',
            f'         echo "/dev/x 100000 0 {inodes} 1% /" ;;',
        ]
    lines += ['  *) exec /usr/bin/df "$@" ;;', "esac"]
    return "\n".join(lines) + "\n"


def _staged_payload(tmp_path: Path) -> Path:
    payload = tmp_path / "payload"
    (payload / "uploads" / "1").mkdir(parents=True)
    (payload / "pg_dump.custom").write_bytes(b"PGDMP" + b"d" * 512)
    (payload / "uploads" / "1" / "a.bin").write_bytes(b"image")
    (payload / "MANIFEST.json").write_text('{"backup_version": 2}\n', encoding="utf-8")
    return payload


def _stage_check(workspace, payload: Path, **overrides):
    env = dict(workspace.env)
    env.update(overrides)
    return _run(
        REPO / "scripts" / "backup-preflight.sh",
        "--stage-check",
        str(payload),
        env=env,
        cwd=workspace.tmp,
    )


def _staged_tar(payload: Path) -> int:
    done = subprocess.run(
        [
            "tar",
            "-C",
            str(payload),
            "-cf",
            "-",
            "pg_dump.custom",
            "uploads",
            "MANIFEST.json",
        ],
        capture_output=True,
        check=True,
    )
    return len(done.stdout)


def _stage_value(stdout: str, label: str) -> int:
    matches = re.findall(rf"^preflight: {re.escape(label)}\s+(\d+)", stdout, re.M)
    if not matches:
        raise AssertionError(f"no preflight {label!r} line in output:\n{stdout}")
    return int(matches[-1])


def _block_aligned_tree(payload: Path, count: int = 2000) -> Path:
    folder = payload / "uploads" / "blocks"
    folder.mkdir()
    data = b"x" * 4096
    for index in range(count):
        (folder / f"b{index:04d}.bin").write_bytes(data)
    return folder


def test_stage_check_measures_tar_stream_not_du_for_block_aligned_files(workspace) -> None:
    payload = _staged_payload(workspace.tmp)
    _block_aligned_tree(payload)
    du = _disk_bytes(payload)
    tar = _staged_tar(payload)
    assert tar > du  # 512-byte headers per file exceed du's block usage
    _stub(workspace.tmp / "bin" / "df", _df_script(available=1 << 30, inodes=1_000_000))
    result = _stage_check(workspace, payload)
    assert result.returncode == 0, result.stderr
    assert _stage_value(result.stdout, "staged payload") == du
    assert _stage_value(result.stdout, "staged archive") == tar
    assert _stage_value(result.stdout, "remaining need") == 2 * tar + (2 << 20)
    assert _stage_value(result.stdout, "remaining need") != 2 * du + (2 << 20)


def test_stage_check_refuses_boundary_where_old_du_formula_would_pass(workspace) -> None:
    payload = _staged_payload(workspace.tmp)
    _block_aligned_tree(payload)
    du = _disk_bytes(payload)
    tar = _staged_tar(payload)
    old_need = 2 * du + (2 << 20)
    new_need = 2 * tar + (2 << 20)
    assert old_need < new_need
    available = ((old_need + new_need) // 2 // 1024) * 1024
    assert old_need <= available < new_need
    _stub(
        workspace.tmp / "bin" / "df",
        _df_script(available=available, inodes=1_000_000),
    )
    result = _stage_check(workspace, payload)
    assert result.returncode != 0
    assert "staged payload no longer fits" in result.stderr
    assert _stage_value(result.stdout, "remaining need") == new_need
    assert _stage_value(result.stdout, "available") == available
    assert (payload / "pg_dump.custom").is_file()
    assert _staged_tar(payload) == tar


def test_stage_check_fails_closed_when_staged_tar_measurement_fails(workspace) -> None:
    payload = _staged_payload(workspace.tmp)
    _stub(workspace.tmp / "bin" / "df", _df_script(available=1 << 30, inodes=1_000_000))
    _stub(workspace.tmp / "bin" / "tar", "#!/usr/bin/env bash\nexit 2\n")
    result = _stage_check(workspace, payload)
    assert result.returncode != 0
    assert "cannot measure the staged payload archive" in result.stderr
    assert (payload / "pg_dump.custom").is_file()


def test_stage_check_fails_closed_when_staged_tar_measurement_is_empty(workspace) -> None:
    payload = _staged_payload(workspace.tmp)
    _stub(workspace.tmp / "bin" / "df", _df_script(available=1 << 30, inodes=1_000_000))
    _stub(workspace.tmp / "bin" / "tar", "#!/usr/bin/env bash\nexit 0\n")
    result = _stage_check(workspace, payload)
    assert result.returncode != 0
    assert "cannot measure the staged payload archive" in result.stderr


def test_stage_check_fails_closed_when_staged_tar_size_is_not_numeric(workspace) -> None:
    payload = _staged_payload(workspace.tmp)
    _stub(workspace.tmp / "bin" / "df", _df_script(available=1 << 30, inodes=1_000_000))
    _stub(
        workspace.tmp / "bin" / "wc",
        "#!/usr/bin/env bash\ncat >/dev/null\necho not-a-number\nexit 0\n",
    )
    result = _stage_check(workspace, payload)
    assert result.returncode != 0
    assert "cannot measure the staged payload archive" in result.stderr


def test_stage_check_succeeds_with_sufficient_bytes_and_inodes(workspace) -> None:
    payload = _staged_payload(workspace.tmp)
    (payload / "uploads" / "extra.bin").write_bytes(b"e" * (1 << 20))
    du = _disk_bytes(payload)
    tar = _staged_tar(payload)
    available = 1 << 30
    _stub(workspace.tmp / "bin" / "df", _df_script(available=available, inodes=16))
    result = _stage_check(workspace, payload)
    assert result.returncode == 0, result.stderr
    assert _stage_value(result.stdout, "staged payload") == du
    assert _stage_value(result.stdout, "staged archive") == tar
    assert _stage_value(result.stdout, "remaining need") == 2 * tar + (2 << 20)
    assert _stage_value(result.stdout, "available") == available
    assert _stage_value(result.stdout, "inodes") == 16
    assert "preflight: inodes           16 free, 16 needed" in result.stdout
    assert "preflight: safe             yes" in result.stdout
    assert "preflight: OK" in result.stdout
    assert (payload / "pg_dump.custom").is_file()


def test_create_stage_check_detects_real_uploads_growth_from_docker_capture(workspace) -> None:
    daily = workspace.root / "daily"
    seeded = _write_complete_set(daily, "pos-backup-testhost-20240101T000000Z")
    before = {path.name: path.read_bytes() for path in daily.iterdir()}
    uploads = Path(workspace.env["BACKUP_UPLOADS_DIR"])
    mutator = workspace.tmp / "grow_uploads.py"
    mutator.write_text(GROW_UPLOADS_SCRIPT, encoding="utf-8")
    mutator.chmod(0o755)
    env = dict(workspace.env)
    env["STUB_UPLOADS_MUTATE"] = str(mutator)
    env["STUB_GROW_FILES"] = "3000"
    env["DF_COUNTER"] = str(workspace.tmp / "df-count.txt")
    env["DF_LIMIT_BLOCKS"] = str(27 * 1024)
    _stub(workspace.tmp / "bin" / "df", DF_LIMIT_AFTER_PREFLIGHT_STUB)
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode != 0
    assert "staged payload no longer fits" in result.stderr
    assert "outgrew the estimate" in result.stderr
    # The Docker/tar fixture mutated the real uploads tree before the copy.
    grown = uploads / "grown"
    assert len(list(grown.glob("*.bin"))) == 3000
    staged_du = _stage_value(result.stdout, "staged payload")
    staged_tar = _stage_value(result.stdout, "staged archive")
    available = _stage_value(result.stdout, "available")
    assert available == 27 * 1024 * 1024
    assert 2 * staged_du + (2 << 20) <= available < 2 * staged_tar + (2 << 20)
    assert not (workspace.root / ".lock").exists()
    assert not list(workspace.root.glob(".staging-*"))
    assert _archives(workspace.root) == [seeded]
    assert {path.name: path.read_bytes() for path in daily.iterdir()} == before


def test_create_refuses_when_staged_payload_tar_measurement_fails(workspace) -> None:
    daily = workspace.root / "daily"
    seeded = _write_complete_set(daily, "pos-backup-testhost-20240101T000000Z")
    before = {path.name: path.read_bytes() for path in daily.iterdir()}
    _stub(workspace.tmp / "bin" / "tar", TarStub)
    result = _create(workspace)
    assert result.returncode != 0
    assert "cannot measure the staged payload archive" in result.stderr
    assert "backup preflight refused after capture" in result.stderr
    assert not (workspace.root / ".lock").exists()
    assert not list(workspace.root.glob(".staging-*"))
    assert _archives(workspace.root) == [seeded]
    assert {path.name: path.read_bytes() for path in daily.iterdir()} == before


@pytest.mark.parametrize(
    ("inode_value", "expected"),
    [
        ("15", "insufficient free inodes after capture"),
        ("-", "cannot determine free inodes after capture"),
    ],
)
def test_create_refuses_after_capture_when_inodes_are_low_or_unknown(
    workspace, inode_value: str, expected: str
) -> None:
    daily = workspace.root / "daily"
    seeded = _write_complete_set(daily, "pos-backup-testhost-20240101T000000Z")
    before = {path.name: path.read_bytes() for path in daily.iterdir()}
    env = dict(workspace.env)
    env["DF_COUNTER"] = str(workspace.tmp / "df-count.txt")
    env["DF_INODE_VALUE"] = inode_value
    _stub(workspace.tmp / "bin" / "df", DF_AFTER_PREFLIGHT_INODES_STUB)
    result = _run(REPO / "scripts" / "backup-create.sh", env=env, cwd=workspace.tmp)
    assert result.returncode != 0
    assert expected in result.stderr
    assert "backup preflight refused after capture" in result.stderr
    assert not (workspace.root / ".lock").exists()
    assert not list(workspace.root.glob(".staging-*"))
    assert _archives(workspace.root) == [seeded]
    assert {path.name: path.read_bytes() for path in daily.iterdir()} == before


def test_successful_backup_publishes_and_verifies_all_five_artifacts(workspace) -> None:
    result = _create(workspace)
    assert result.returncode == 0, result.stderr
    assert "preflight: staged archive" in result.stdout
    archives = _archives(workspace.root)
    assert len(archives) == 1
    archive = archives[0]
    prefix = archive.name[: -len(".tar.enc")]
    daily = archive.parent
    expected = sorted(
        [
            f"{prefix}.tar.enc",
            f"{prefix}.tar.enc.sha256",
            f"{prefix}.config.enc",
            f"{prefix}.config.enc.sha256",
            f"{prefix}.manifest.json",
        ]
    )
    assert sorted(path.name for path in daily.iterdir()) == expected
    for name in expected:
        assert (daily / name).stat().st_size > 0
    normal = _verify(workspace, str(archive))
    assert normal.returncode == 0, normal.stdout + normal.stderr
    full = _verify(workspace, "--full", str(archive))
    assert full.returncode == 0, full.stdout + full.stderr
    assert "VERIFICATION PASSED" in normal.stdout
