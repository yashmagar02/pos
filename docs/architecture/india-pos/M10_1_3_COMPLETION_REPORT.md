# M10.1.3 Completion Report — update path and Docker state hardening

**Date:** 2026-12-14 (IST)
**Branch:** `india-pos-development`
**Implementation commit:** `062028e06` — *M10.1.3: harden backup paths and Linux
access*
**Status:** Implemented, locally tested.
**Not CI validated.** GitHub Actions remains unavailable for `yashmagar02/pos`.

---

## 1. Findings closed

| Finding | Correction |
|---------|------------|
| `update-local.sh` still created a plaintext `.sql` dump when `AGE_PUBLIC_KEY`/`age` was missing, ran `chmod 700 backups`, and backed up only PostgreSQL | Replaced with the canonical encrypted five-artifact flow; no plaintext fallback; shared `2750/0640` policy |
| `deploy-backup.sh` treated "no running DB container" plus "no archive" as a virgin install, even with a stopped container or existing data volume | Detect stopped containers and the `pos_pgdata` volume; fail closed when data exists but the DB is not running |
| Linux permission evidence checked mode bits only | Added a Linux test that uses the backend UID and verifies read, denied write/delete, and denied private-key access |

## 2. Files

`update-local.sh`, `scripts/deploy-backup.sh`, `back/tests/test_backup_scripts.py`.

## 3. Tests (local, `pos-back` container)

`tests/test_backup_status.py` + `tests/test_backup_scripts.py`
→ **54 passed, 3 skipped** (git-worktree tests; git absent in the container).

Added: `test_linux_acceptance_backend_uid_can_read_not_write`,
`test_deploy_refuses_when_stopped_container_exists`,
`test_deploy_refuses_when_data_volume_exists`.

## 4. Limitations carried into M10.1.4

* Piping Docker queries through `head`/`grep` meant a Docker error could still
  look like an empty result (fixed in M10.1.4 with an explicit state model).
* `update-local.sh` still assumed `backups/daily` existed and picked the newest
  archive by mtime instead of the exact archive (fixed in M10.1.4).
* The age recipient contract was still inconsistent with
  `config.env.local.example` (fixed in M10.1.4).
