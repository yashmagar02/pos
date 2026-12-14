# M10.1.4 Completion Report — Age recipient, Docker state, update reporting

**Date:** 2026-12-14 (IST)
**Branch:** `india-pos-development`
**Implementation commit:** `be118221d` — *M10.1.4: harden backup recipient, docker
state and update path*
**Status:** Implemented, locally tested, runtime tested against the live Compose
service.
**Not CI validated.** GitHub Actions is unavailable for `yashmagar02/pos`
(repository administration is not held by the account); no workflow run exists
for this commit.

---

## 1. Findings closed

| ID | Finding | Correction |
|----|---------|------------|
| A (P1) | `config.env.local.example` documented `AGE_PUBLIC_KEY`, but `backup-create.sh` only read `BACKUP_AGE_RECIPIENT_FILE`/the legacy recipient file, so a correctly configured install could fail to encrypt | `AGE_PUBLIC_KEY` in the config file is now authoritative, read with `sed` (never sourced). Precedence: `BACKUP_AGE_RECIPIENT_FILE` → `AGE_PUBLIC_KEY` env → `AGE_PUBLIC_KEY` in config → legacy `<root>/age-recipient.txt`. Malformed value aborts. No plaintext fallback. |
| B (P1) | Failed `docker compose ps`/`volume ls` pipelines could be read as an empty database, reaching the virgin-install branch | Explicit state model `RUNNING` / `EXISTING_STOPPED` / `EXISTING_VOLUME` / `ABSENT` / `UNKNOWN`. Any Compose/daemon/permission error or ambiguous output is `UNKNOWN` and aborts. The volume is resolved through the Compose project, not an assumed name. |
| C (P1) | `update-local.sh` assumed `backups/daily`, selected the newest archive by mtime, and passed malformed compose options | New `scripts/update-backup.sh` creates both directories, applies the shared policy, reports (never deletes) legacy `.sql`, creates+verifies the set, and prints the exact archive from `--result-file`. The compose flags are sliced correctly. |
| D (P1) | Linux access had mode-bit evidence only | Live Compose acceptance: the real `pos-back` service (`1000:1000`, `/backups:ro`) reads all five artifacts, cannot create or delete, and the key is not under the backup root. Docker-volume run proves the policy script (`2750`/`0640`) and `PermissionError` on the key. |

## 2. Files

New: `scripts/update-backup.sh`.
Modified: `scripts/backup-create.sh`, `scripts/deploy-backup.sh`,
`update-local.sh`, `install-local.sh`, `config.env.local.example`,
`LOCAL_DEPLOYMENT.md`, `back/tests/test_backup_scripts.py`.

## 3. Age configuration contract

```
# config.env
AGE_PUBLIC_KEY=age1...
```

* Read with `sed -n 's/^AGE_PUBLIC_KEY=//p'`, never executed.
* `BACKUP_AGE_RECIPIENT_FILE` still works and takes precedence when set.
* Missing recipient with `BACKUP_ENCRYPTION=auto` and no GPG recipient → fail
  before any dump.
* The private identity stays outside the repository and backup root
  (`BACKUP_AGE_IDENTITY_FILE`, default `$HOME/.pos-backup/age-identity.txt`).
* Tests: selection from the documented config key, missing key fails before work,
  malformed key is rejected, legacy file still works, and the private identity is
  never required or echoed.

## 4. Docker state runtime check (live stack)

```
$ BACKUP_ROOT=... DEPLOY_COMPOSE_OPTS="--env-file config.env -f docker-compose.yml -f docker-compose.dev.yml" \
    ./scripts/deploy-backup.sh
Database state: RUNNING
Creating encrypted pre-deploy backup under ...
ERROR: no encryption available: set AGE_PUBLIC_KEY in the config file ...
EXIT=1
```

The live database was correctly classified `RUNNING`; because the dev config has
no recipient, backup creation failed closed before writing anything. No plaintext
SQL was produced.

## 5. Live Compose acceptance (Task D)

`docker exec pos-back …` against the real service:

| Check | Result |
|-------|--------|
| Identity / mount | `uid=1000 gid=1000`; `/backups` mounted `ro` |
| Read payload, payload `.sha256`, config, config `.sha256`, manifest | PASS (five artifacts) |
| `verify_set` | complete |
| `local_backup` | `stale` (correct: newest set is from 2026-12-11, older than the stale threshold) |
| Create artifact | denied (`OSError`) |
| Delete artifact | denied (`OSError`) |
| Age identity under `/backups` | none; read denied |

Docker-volume run (Linux filesystem, writer root + policy script, reader
`1000:1000`): modes `2750 0:1000` / `0640 0:1000`, status `available`, create and
delete denied, key `PermissionError`, corrupt config → `failed`.

Raw output: `tmp/m1014-live-acceptance.log`, `tmp/m1014-linux-access.log`,
`tmp/m1014-state-check.log` (git-ignored local evidence).

## 6. Tests (local, `pos-back` container)

`python -m pytest tests/test_backup_status.py tests/test_backup_scripts.py -q`
→ **68 passed, 3 skipped** (git-worktree tests; git absent in the container).

New coverage:
* age: config-key selection, missing recipient, malformed recipient, private-key
  non-use;
* deploy state matrix: running, stopped container, existing volume, virgin,
  daemon down, invalid compose config, `ps` failure, `ps -a` failure, volume
  failure, ambiguous JSON;
* exact `--result-file` archive reporting;
* `update-backup.sh`: creates `daily/`, reports legacy dumps without deleting,
  prints the exact archive, aborts on failure.

`bash -n` on all touched scripts and `python -m py_compile` on the test file are
clean. `docker compose … config --quiet` is clean for the dev, local and
production overlays.

## 7. Remaining limitations

* No CI regression gate exists (external blocker: repository administration).
* Age encryption selection is unit-tested with an `age` binary stub; this host
  has no real `age` binary, so a real-age encryption run was **not** executed.
  `install-local.sh` installs `age` on Linux and can now read the recipient.
* Live acceptance uses the Windows Docker Desktop bind mount, where POSIX modes
  are emulated; mode/DAC evidence comes from the Docker-volume run.
* Still open: clean-host drill (M10.4b), scheduling/promotion (M10.2) and offsite
  (M10.3) remain unimplemented.
