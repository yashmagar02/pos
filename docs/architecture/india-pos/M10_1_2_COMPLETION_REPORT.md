# M10.1.2 Completion Report — complete backup-set integrity and Linux access

**Date:** 2026-12-14 (IST)
**Branch:** `india-pos-development`
**Implementation commit:** `c402aa0d4` — *M10.1.2: complete backup-set integrity
and Linux access hardening*
**Status:** Implemented, locally tested, Linux-runtime tested (backup access).
**Not CI validated.** GitHub Actions is unavailable for `yashmagar02/pos`
(HTTP 422/403; account `admin:false`), so no workflow run backs this milestone.

---

## 1. Scope delivered

| # | Change |
|---|--------|
| 1 | `local_backup` reports `available` only when the **complete five-artifact set** verifies; missing/corrupt config reports `failed`; the status cache key covers all five artifacts |
| 2 | Pruning counts only complete verified sets, never deletes the newest verified set, and a failed new run never prunes |
| 3 | Linux policy: directories `2750` (setgid), artifacts `0640`, group = backend GID; backend UID can read, cannot write; the private key is not under the backup root; installer and scripts enforce the same policy |
| 4 | `scripts/deploy-amvara9.sh` no longer creates plaintext `.sql` dumps; `scripts/deploy-backup.sh` creates and verifies the encrypted set |
| 5 | The drill builds the backend from a detached worktree at the commit recorded in the archive and records reconciled timings |

## 2. Files

New: `back/app/backup_set.py`, `scripts/backup-permissions.sh`,
`scripts/backup-set.py`, `scripts/deploy-backup.sh`,
`scripts/git-worktree-at-commit.sh`.
Modified: `back/app/main.py`, `back/tests/test_backup_status.py`,
`back/tests/test_backup_scripts.py`, `install-local.sh`,
`scripts/backup-create.sh`, `scripts/backup-restore-drill.sh`,
`scripts/backup-verify.sh`, `scripts/deploy-amvara9.sh`.

## 3. Single verification rule

`back/app/backup_set.py` (stdlib only, no decryption, incremental hashing) defines
"complete set": payload, payload `.sha256`, encrypted config, config `.sha256`,
sidecar manifest, all consistent. It is used by the API status
(`_local_backup_status`), the pruning step in `backup-create.sh`, and the CLI
(`scripts/backup-set.py`, and normal mode of `backup-verify.sh`).

## 4. Linux access acceptance (runtime, Docker volume)

Environment: Linux containers on Docker Desktop, filesystem = Docker volume (not
the Windows bind mount). Writer runs as root and applies the shared policy
`scripts/backup-permissions.sh`; reader runs as the Compose service identity
`1000:1000` with the backup root mounted `:ro`.

| Check | Result |
|-------|--------|
| Directory/artifact modes after the policy script | `2750 0:1000` dirs; `0640 0:1000` all five artifacts |
| Read all five artifacts | PASS |
| `verify_set` | complete |
| `local_backup` status | `available` |
| Create artifact | denied (OSError) |
| Delete artifact | denied (OSError) |
| Read private age identity | denied (`PermissionError`) |
| Corrupt config artifact | `verify_set` incomplete, status `failed` |

Raw output was captured locally in `tmp/m1012-linux-access.log` (git-ignored;
not part of the repository).

## 5. Drill re-run (recorded commit, reconciled timings)

Archive: `pos-backup-Hermione-20261211T115944Z.tar.enc`, 150886 bytes,
sha256 `a2f18e66…13158`, GnuPG, 12 uploads / 78401 bytes, schema
`20261210120000`.

- Worktree commit: `587c4e54cbffb99219d050e9f832fbb55f5533a7`
- Image: `pos-drill-back:587c4e54cbff` (`sha256:9b386d95…`)
- Counts 10/10, sequences 11/11, startup `/health` 200, uploads 3× HTTP 200
  identical, financial PASS.
- Timings: preflight 13.102 | source-build 19.038 | provisioning 18.173 |
  decrypt 0.675 | db-restore 8.309 | uploads 0.621 | config 2.383 |
  startup 14.138 | other 14.218 | **total 90.657 s**;
  76.439 + 14.218 = 90.657 (reconciles).

The original 2026-12-11 drill used the current `back/` checkout and its totals
did not reconcile; see `M10_DRILL_REPORT.md` §13.

## 6. Tests (local, in the `pos-back` container)

`python -m pytest tests/test_backup_status.py tests/test_backup_scripts.py -q`
→ **53 passed, 2 skipped**. Skips: the two git-worktree tests (no git binary in
the container). They were exercised separately on the host.

Covered: complete-set status matrix (missing/corrupt artifact → `failed`),
pruning eligibility matrix, deploy create/verify and abort cases, drill
fail-closed cases, Linux permission policy.

`bash -n` on the changed scripts, Python AST checks, and
`docker compose … config --quiet` for the local and production overlays were
clean. `/api/system/capabilities` reported `local_backup: "available"` against
the dev stack.

## 7. Limitations

* Linux access was proven on a Docker volume with the service UID/GID and a
  read-only mount; the Windows bind mount cannot evidence POSIX modes.
* The restore drill is local, same-host, warm-image evidence, not M10.4b.
* No CI run exists for `c402aa0d4`; results are local only.
