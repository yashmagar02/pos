"""End-to-end tests for scripts/backup-create.sh, backup-verify.sh and the
demo-reset guard (M10.1.1).

Real scripts run in bash with a PATH-stubbed docker/age, so no database is
touched and no destructive command ever runs. Skipped where bash is unusable
(the Windows checkout uses a broken WSL bash) - CI backend tests run these.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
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
  *"-C /app"*)             tar -C "$STUB_UPLOADS_PARENT" -cf - uploads; exit 0 ;;
esac
echo "docker stub: unhandled: $*" >&2
exit 99
"""

AGE_STUB = """#!/usr/bin/env bash
set -eu
out=""; src=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o|--output) out="$2"; shift 2 ;;
    -r|--recipient|-i|--identity) shift 2 ;;
    -d|--decrypt) shift ;;
    *) src="$1"; shift ;;
  esac
done
[ -n "$out" ] || { echo "age stub: no output file" >&2; exit 2; }
cp "$src" "$out"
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
    (root / "age-identity.txt").write_text("AGE-SECRET-KEY-TEST\n", encoding="utf-8")

    env = dict(os.environ)
    env.update(
        {
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "BACKUP_ROOT": str(root),
            "BACKUP_CONFIG_FILE": str(config),
            "BACKUP_ENCRYPTION": "age",
            "BACKUP_AGE_RECIPIENT_FILE": str(root / "age-recipient.txt"),
            "BACKUP_AGE_IDENTITY_FILE": str(root / "age-identity.txt"),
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
    assert "checksum mismatch" in result.stderr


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
    assert "sidecar missing" in result.stderr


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


def _seed_archives(daily: Path, count: int, *, start_day: int = 1) -> list[Path]:
    seeded = []
    for day in range(start_day, start_day + count):
        base = f"pos-backup-testhost-202401{day:02d}T000000Z"
        archive = daily / f"{base}.tar.enc"
        content = f"old-{day}".encode()
        archive.write_bytes(content)
        (daily / f"{base}.tar.enc.sha256").write_text(
            f"{_sha(content)}  {base}.tar.enc\n", encoding="utf-8"
        )
        (daily / f"{base}.manifest.json").write_text("{}", encoding="utf-8")
        (daily / f"{base}.config.enc").write_bytes(b"cfg")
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
    assert "checksum mismatch" in (result.stdout + result.stderr)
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
