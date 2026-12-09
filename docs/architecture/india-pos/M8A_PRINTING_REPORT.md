# M8a - Printing Software Report

**Result:** M8a printing software implemented. Physical printer output and
Devanagari legibility on paper are **Not tested** (no hardware purchased). Nothing
in this report is a claim of hardware compatibility.

## Scope delivered

M8a extends the existing print queue / LAN agent / ESC/POS renderer; no second
print system was created.

| Area | What changed | Evidence |
|------|--------------|----------|
| Duplicate suppression | Re-requesting a kitchen/bar/receipt job for an order with an open (pending/claimed) job returns the existing job instead of queuing a second ticket. A reprint after done/failed is still allowed. | `back/app/print_service.py` (`create_job`); unit test `test_duplicate_order_job_is_not_queued_twice` (PostgreSQL required) |
| Retry | `POST /print-jobs/{id}/retry` requeues a failed/cancelled job, clearing error, claim and completion. Printed (done) jobs are never re-sent silently. | `back/app/print_service.py` (`retry_job`), `back/app/print_routes.py`; unit test `test_failed_job_can_be_retried` |
| Queue visibility | `GET /print-jobs/status` returns `job_counts` per status and the five most recent `failed_jobs`. | `tenant_bridge_status` |
| Reachability | Agent heartbeat reports a TCP connect result per role (`reachable`, `error`); no bytes are sent. Backend exposes `printers_reachable` and per-printer state; UI shows unreachable printers and a warning. | `scripts/print-agent/print_agent.py`, `back/app/print_service.py`, `front/src/app/settings/print-settings.component.ts` |
| Test prints | Existing per-role test print kept; result updates the queue view. | `create_test_job` |
| Dry-run | `PRINT_AGENT_DRY_RUN=1` writes bytes to `PRINT_AGENT_DRY_RUN_DIR` (Compose: `tmp/print-agent/`), plus a readable `.txt` preview. | `print_agent.py` |
| Paper / protocol | 58 mm (32 col) and 80 mm (48 col) already supported; `print_protocol` from the job payload overrides `escpos`/`plain`. | `print_agent.py` |
| Devanagari | `PRINT_AGENT_RASTER=auto|off|force` rasterizes text ESC/POS cp437 cannot encode (Hindi/Marathi) via Pillow `GS v 0`. Font via `PRINT_AGENT_FONT_PATH`; container ships Noto Sans Devanagari. | `print_agent.py`, `scripts/print-agent/Dockerfile` |
| Agent version | `AGENT_VERSION` / `EXPECTED_PRINT_AGENT_VERSION` bumped to `1.4.0`; mismatch still shows the update banner. | `print_agent.py`, `back/app/print_agent_version.py` |
| i18n | New printing keys added to `en.json`; other locales fall back to English. | `front/public/i18n/en.json` |

## Tests that ran here

| Check | Label | Command / result |
|-------|-------|------------------|
| Agent unit tests | **Verified in clean local environment** | `python -m unittest discover -s tests -p test_print_agent_escpos.py` -> 8 tests, OK (1 skipped: no TrueType font on host) |
| Raster selection (Hindi/Marathi vs ASCII) | **Verified in clean local environment** | `test_devanagari_selects_raster_and_ascii_does_not` |
| Plain protocol never rasters | **Verified in clean local environment** | `test_plain_protocol_never_rasters` |
| Raster framing (`GS v 0`, init, cut) | **Simulated** | Runs when a TrueType font exists; skipped on this host |
| Reachability probe | **Verified in clean local environment** | `test_probe_printer_reachable` (loopback listener + closed port) |
| Python syntax | **Verified in clean local environment** | `python -m py_compile` on changed backend modules |
| Compose parse | **Verified in clean local environment** | `docker compose ... config --quiet` -> `CONFIG_OK` |
| Angular build | **Verified in clean local environment** | `npx ng build --configuration development` succeeded |
| Backend print tests | **Not tested** | `back/tests/test_print_jobs.py` needs PostgreSQL/Docker; no daemon here |
| Docker image build (Pillow + fonts) | **Designed only** | Dockerfile not built; font path unverified in container |
| Physical print / Devanagari legibility | **Not tested** | no printer hardware |
| Cash drawer kick | **Not implemented** | FR-PRT-05 out of M8a scope |

## Known limits

- Raster shaping depends on Pillow's libraqm. Without it, Devanagari conjuncts and
  matras may be positioned incorrectly; the container intends to supply it but
  this is unverified until the image is built and printed.
- `printers_reachable` is a TCP connect only. A printer that accepts the
  connection but cannot print is not detected.
- Retry is manual. There is no automatic retry/backoff loop.
- Queue counts are tenant-wide, not per agent.
- Hindi/Marathi receipts fall back to English labels where UI translations are
  missing.

## Files changed

- `back/app/print_service.py`, `back/app/print_routes.py`,
  `back/app/print_agent_version.py`
- `scripts/print-agent/print_agent.py`, `scripts/print-agent/Dockerfile`
- `front/src/app/services/api.service.ts`,
  `front/src/app/settings/print-settings.component.ts`, `front/public/i18n/en.json`
- `back/tests/test_print_agent_escpos.py`, `back/tests/test_print_jobs.py`
- `docker-compose.local.yml`, `config.env.local.example`

---

# M8a.1 - Print-job reliability (follow-up)

This section supersedes the M8a rows above where they conflict. The print system
was hardened, not redesigned.

## Duplicate suppression (database enforced)

- Partial unique index `uq_print_job_open_order_role` on
  `print_job (tenant_id, order_id, job_type, printer_role)` where
  `status IN ('pending','claimed') AND order_id IS NOT NULL`.
- An open job is one pending/claimed row per tenant+order+type+role. Terminal
  jobs (done/failed/cancelled) and order-less test prints are outside the index,
  so reprints and test prints keep working. Tenant isolation is inherent: the
  index is keyed on `tenant_id`.
- `create_job` keeps the fast-path check, then catches `IntegrityError`, rolls
  back, and returns the winning open job instead of a 500 on a lost race.
- Migration `back/migrations/20261209120000_print_job_open_unique.sql` first
  cancels older duplicate open rows (keeps the oldest per group, marks the rest
  `cancelled` with an explanatory `error_message`) and then creates the index, so
  the migration cannot fail on pre-existing duplicates.

### Dedupe migration proof (PostgreSQL 18)

Ran the migration body inside a transaction with three pre-seeded open jobs for
the same order/role:

```text
open_before = 3
UPDATE 2
open_after  = 1
CREATE INDEX
ROLLBACK
```

The index was then confirmed on the migrated database:

```text
uq_print_job_open_order_role
```

## Retry and delivery semantics

Lifecycle: `pending -> claimed -> done | failed`, plus staff `cancelled`.

| Scenario | Behaviour |
|----------|-----------|
| Agent claims, then crashes before printing | Job stays `claimed`. After 5 minutes it appears under **Stale claims**. No automatic requeue. |
| Printer receives bytes, agent loses the ack | Job stays `claimed` until staff review. **At-most-once**: nothing is resent automatically. |
| Duplicate completion request | Idempotent: terminal jobs are returned unchanged; a late failure cannot regress `done`. |
| Retry while another agent holds a claim | `409` with the conflicting job id; staff must cancel or wait. |
| Concurrent enqueue from two requests | One open job (partial unique index); both callers get the same job. |

Trade-off: automatic retry would guarantee at-least-once delivery but can print
duplicate kitchen tickets, since a network printer cannot be asked whether it
already printed. The system therefore chooses at-most-once and makes recovery an
explicit staff action (Cancel, then Retry). Cancel-then-retry may duplicate a
ticket if the printer already had the bytes; the UI and `LOCAL_DEPLOYMENT.md`
state this.

Claims are atomic: `UPDATE ... WHERE id IN (SELECT id ... FOR UPDATE SKIP
LOCKED)`, so two agents can never receive the same job.

## Devanagari shaping fails safely

- Agent heartbeat now carries `raqm_available`, `raster_available`,
  `font_available`, `devanagari_font_available`, `font_path`,
  `devanagari_font_path`, `pillow_version`, and `raster_mode`.
- Backend sanitises and stores these (bounded strings/bools), returns them in
  `/print-jobs/status` under `raster`, and adds `stale_claimed_jobs`.
- For Hindi/Marathi text in raster mode, a missing RAQM or Devanagari font raises
  `RasterUnsupported`, the job is acked `failed` with an actionable message, and
  **no unshaped output is printed**.
- ASCII/CP437 receipts never require RAQM. `PRINT_AGENT_RASTER=off` and the
  `plain` protocol still bypass raster entirely.
- Devanagari font acceptance is explicit: either a whitelisted font path or a
  recognised Devanagari font family for `PRINT_AGENT_FONT_PATH`; a random
  Latin-only font is rejected instead of rendering tofu.
- Agent version bumped to `1.5.0`.

### Final image verification

`docker build -t pos-print-agent:m8a1 scripts/print-agent` succeeds. Capabilities
read from inside the built image:

```text
pillow_version           11.0.0
raqm_available           True
font_available           True
font_path                /usr/share/fonts/truetype/noto/NotoSans-Regular.ttf
devanagari_font_available True
devanagari_font_path     /usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf
raster_available         True
```

Rendering inside that image:

```text
hi raster bytes 5155  gs_v0 True  cut True
mr raster bytes 3571  gs_v0 True  cut True
ascii needs raster: False
```

The build asserts both conditions (`test -f` on the Noto path and
`PIL.features.check("raqm")`), so a future base-image change fails the build
instead of shipping a broken agent. The first build attempt failed on a typo in
the assertion itself; fixed and rebuilt.

## Settings UI

- Agent online, printer TCP reachable, and unknown are now three distinct states
  (`true` / `false` / `unknown`), each with its own label.
- Printer row shows `unknown` when the agent is in dry-run or has not probed yet.
- A hint states that TCP reachable only proves the network path, not print
  readiness.
- Heartbeat time is shown; raster capability shows an OK / no-RAQM / no-font
  message.
- **Stale claims** section lists claims older than 5 minutes with a Cancel
  button and the duplicate-print warning.
- New strings translated in `en.json`, `hi.json`, `mr.json`; English remains the
  fallback for keys a locale does not define.

## Tests run for M8a.1

| Check | Label | Exact result |
|-------|-------|--------------|
| Backend print tests (PostgreSQL 18, in `pos-back` image) | **Verified in clean local environment** | `python -m unittest tests.test_print_jobs` -> 23 tests, OK (1 skipped: agent script not mounted) |
| Concurrent enqueue (2 threads, real Sessions) | **Verified in clean local environment** | `test_two_concurrent_enqueues_create_one_open_job` -> ok; one open row |
| Completed-job reprint | **Verified in clean local environment** | `test_completed_job_can_be_reprinted_same_role` -> ok, new job id, status `pending` |
| Duplicate completion idempotent | **Verified in clean local environment** | `test_duplicate_completion_does_not_regress_done` -> ok, status stays `done` |
| Stale claim cancel + retry | **Verified in clean local environment** | `test_stale_claim_can_be_cancelled_then_retried` -> ok |
| Retry conflicts with an open job | **Verified in clean local environment** | `test_retry_conflicts_with_another_open_job` -> 409 with conflict id |
| Raster capabilities in status | **Verified in clean local environment** | `test_bridge_status_exposes_raster_capabilities` -> ok |
| Agent tests on host | **Verified in clean local environment** | 16 tests, OK (1 skipped: host Pillow has no RAQM path check) |
| Agent tests inside `pos-back` image with `scripts/` mounted | **Verified in clean local environment** | 16 tests, OK (2 skipped: no fonts in that image) |
| Migration on fresh database | **Verified in clean local environment** | `python -m app.migrate` applied `20261209120000`; re-run reports up to date |
| Dedupe of pre-existing duplicates | **Verified in clean local environment** | 3 open -> 1 open, index created |
| Print-agent image build (Pillow + RAQM + fonts) | **Verified in clean local environment** | image built; RAQM True and Noto Devanagari present |
| Hindi/Marathi raster in the built image | **Verified in clean local environment** | non-empty `GS v 0` output with cut for both scripts |
| Angular build | **Verified in clean local environment** | `ng build --configuration development` complete, 176 routes prerendered |
| Physical Devanagari legibility on paper | **Not tested** | no printer hardware |
| Cash drawer kick | **Not implemented** | out of scope |

## Remaining limits (M8a.1)

- Physical print quality, Devanagari shaping on paper, and printer-specific raster
  quirks are unverified until hardware is inspected.
- `printers_reachable` is still a TCP connect only; a printer that accepts the
  connection but cannot print is not detected.
- There is no automatic retry/backoff; recovery is staff-driven by design.
- Queue counts are tenant-wide, not per agent.

## Files changed in M8a.1

- `back/migrations/20261209120000_print_job_open_unique.sql` (new)
- `back/app/models.py` (partial unique index + heartbeat capability fields)
- `back/app/print_service.py` (atomic claim, idempotent ack, retry conflict,
  cancel, stale claims, raster capabilities)
- `back/app/print_routes.py` (`POST /print-jobs/{id}/cancel`)
- `back/app/print_agent_version.py` (expected `1.5.0`)
- `scripts/print-agent/print_agent.py` (capabilities, fail-safe raster,
  Devanagari font whitelist, version `1.5.0`)
- `scripts/print-agent/Dockerfile` (libraqm0, fonts-noto-core, build assertion)
- `front/src/app/services/api.service.ts`,
  `front/src/app/settings/print-settings.component.ts`
- `front/public/i18n/en.json`, `hi.json`, `mr.json`
- `back/tests/test_print_jobs.py`, `back/tests/test_print_agent_escpos.py`
- `LOCAL_DEPLOYMENT.md`
