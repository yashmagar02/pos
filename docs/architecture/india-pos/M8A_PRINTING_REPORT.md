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
