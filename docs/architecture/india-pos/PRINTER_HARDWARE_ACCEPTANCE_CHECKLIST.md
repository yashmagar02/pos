# India POS - Printer Hardware Acceptance Checklist

**Status:** **nothing in this file has been executed on physical hardware.**
It is the checklist for the hardware session planned for next week.
**Software status:** M8a.1 (job queue, ESC/POS raster for Devanagari, RAQM/font
asserted at image build). See `M8A_PRINTING_REPORT.md`.
**Related:** `M7_HARDWARE_AND_NETWORK_REQUIREMENTS.md`,
`MOBILE_TABLET_COMPATIBILITY.md`, `LOCAL_DEPLOYMENT.md` section 9.

Rules for the session:

1. Record the exact printer model, firmware, paper width and network address.
2. Every row gets a **PASS / FAIL / BLOCKED** plus the printed artifact kept
   (photo or the paper itself) and the agent log excerpt.
3. A software success (dry-run file, agent "printed") is **not** a hardware pass.
4. If a test fails, capture `docker compose logs --tail=200 print-agent` before
   changing anything.
5. Do not turn on `PRINT_AGENT_DRY_RUN=1` for the actual print rows.

---

## 0. Equipment and setup

| Item | Required | Recorded |
|------|----------|----------|
| 58 mm thermal printer | yes | model / firmware: |
| 80 mm thermal printer | yes | model / firmware: |
| Epson TM-T88VII (if available) | optional | serial: |
| Epson TM-m30III (if available) | optional | serial: |
| Cash drawer attached to printer (if available) | optional | model: |
| Server with the POS stack running | yes | commit: |
| Tablet/phone for the order screen | yes | model: |
| Printer on the same LAN as the server | yes | printer IP: |
| Router/firewall allows server → printer TCP 9100 | yes | verified: |

Configure in `config.env` (on Windows: `notepad config.env`), then restart the agent:

```
KITCHEN_PRINTER_HOST=<ip>
KITCHEN_PRINTER_PORT=9100
BAR_PRINTER_HOST=<ip>
BAR_PRINTER_PORT=9100
RECEIPT_PRINTER_HOST=<ip>
RECEIPT_PRINTER_PORT=9100
```

```
docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml restart print-agent
```

Windows: `.\pos-local.ps1 health`; Linux: `./health-check-local.sh`.
The agent must show an authenticated heartbeat within 60 s and a reachable
printer. **Reachable is not print-ready** - continue with the rows below.

---

## 1. Queue and connectivity baseline

| # | Test | Expected | Result |
|---|------|----------|--------|
| 1.1 | Agent starts with a valid token | container running, heartbeat < 60 s | |
| 1.2 | Invalid token | agent logs auth failure, no heartbeat; app shows offline | |
| 1.3 | Printer powered off | heartbeat reports `reachable=false`; app/health show it | |
| 1.4 | Printer powered on again | next heartbeat shows reachable without restarting the agent | |
| 1.5 | Printer unreachable at print time | job ends `failed` with an actionable error; no silent loss | |

---

## 2. Receipt printing - 80 mm

| # | Test | Expected | Result |
|---|------|----------|--------|
| 2.1 | Print a receipt from a real order (English) | full receipt, aligned columns, cut at the end | |
| 2.2 | Hindi receipt | Devanagari renders as shaped glyphs (raster), not boxes | |
| 2.3 | Marathi receipt | same as 2.2 | |
| 2.4 | Mixed English + Hindi/Marathi | both scripts legible, no tofu | |
| 2.5 | Long item name wraps | wraps inside the paper width, no clipping | |
| 2.6 | Total/tax lines | numbers align, currency symbol correct | |
| 2.7 | QR code (if enabled on the receipt) | scans with a phone camera | |
| 2.8 | Re-print of the same order | duplicate is explicit (staff-triggered), no auto resend | |

---

## 3. Receipt printing - 58 mm

Repeat 2.1-2.7 with the 58 mm printer and the tenant paper width set to 58 mm
(32 columns). Focus rows:

| # | Test | Expected | Result |
|---|------|----------|--------|
| 3.1 | English receipt | no overflow, no clipped right edge | |
| 3.2 | Hindi / Marathi receipt | shaped glyphs, readable size | |
| 3.3 | 80 mm job sent to 58 mm printer (misconfiguration) | fails visibly or wraps - never silently truncated | |

---

## 4. Kitchen and bar tickets

| # | Test | Expected | Result |
|---|------|----------|--------|
| 4.1 | Send a kitchen order | ticket prints on the kitchen printer only | |
| 4.2 | Send a bar item | ticket prints on the bar printer only | |
| 4.3 | Item added to an open order | delta ticket prints, previous items not repeated | |
| 4.4 | Course pacing / hold-fire | held items print only when fired | |
| 4.5 | Ticket contains table, waiter, time, item, qty, notes | all present and readable | |
| 4.6 | Hindi/Marathi kitchen ticket | Devanagari shaped correctly | |
| 4.7 | Two orders at the same time | both print, no interleaving/garbling | |

---

## 5. Failure conditions

| # | Test | Expected | Result |
|---|------|----------|--------|
| 5.1 | Paper out during print | printer stops/errors; job fails or stale claim is visible; staff see it in Settings -> Printing | |
| 5.2 | Paper replaced, job retried | retry prints successfully | |
| 5.3 | Cover open | same as 5.1; closing the cover and retrying works | |
| 5.4 | Network cable/Wi-Fi pulled mid-print | job not silently marked done; stale claim listed after the timeout | |
| 5.5 | Network restored | heartbeat recovers; retry prints | |
| 5.6 | Printer power-cycled while idle | reachable again after restart without agent restart | |
| 5.7 | Printer power-cycled mid-print | no hung job; stale claim path works | |
| 5.8 | Server reboot with a queued job | job survives in PostgreSQL and prints after recovery (or is explicitly retried) | |
| 5.9 | Agent container restart | reconnects, no duplicate of already-acked jobs | |
| 5.10 | Printer IP changed | health shows unreachable until `config.env` is updated | |

---

## 6. Cash drawer

**Software status: the ESC/POS drawer kick is not implemented** (out of M8a
scope). Do not mark these as pass.

| # | Test | Expected | Result |
|---|------|----------|--------|
| 6.1 | Drawer connected to the printer, receipt printed | drawer does **not** open automatically | BLOCKED (not implemented) |
| 6.2 | Manual kick via printer's own test button | drawer opens (proves the cable) | |
| 6.3 | Decide whether drawer support is required | product decision, see `PENDING_DECISIONS.md` | |

---

## 7. Standards / signage

| # | Test | Expected | Result |
|---|------|----------|--------|
| 7.1 | Receipt shows restaurant name, address, GSTIN placeholder state | matches the configured tenant | |
| 7.2 | No GST tax invoice claim before the CA decision | invoice template still labelled as non-authoritative | |
| 7.3 | FSSAI / legal footer text (if configured) | printed completely | |

---

## 8. Sign-off

| Field | Value |
|-------|-------|
| Date | |
| Site | |
| Tester | |
| Commit / image tag | |
| Printers tested | |
| Tests passed | __ / __ |
| Tests failed | |
| Blocked | |
| Artifacts stored | (folder / photo references) |

**Known limits to repeat to the customer after a successful session:**

- Printing is at-most-once; a lost ack leaves a stale claim that staff must
  resolve explicitly. Cancel-then-retry can duplicate a ticket.
- Printer reachability is a TCP check. Paper, cover, power and firmware state
  are only known from the print result.
- No card payments, no USB/Bluetooth printers, no cash-drawer kick.
