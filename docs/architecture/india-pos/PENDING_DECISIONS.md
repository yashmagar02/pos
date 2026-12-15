# India POS - Pending Decisions

**Updated:** M9.2.1 (security/idempotency hardening and automated acceptance done; physical WAN and hardware acceptance still pending - M9-ACC-01/02/03). **M10.1.1–M10.1.4** backup creation, verification, complete-set integrity, Linux access policy, canonical deploy/update backups, fail-closed Docker state detection and the destructive-reset guard are implemented and tested (see `M10_1_1_COMPLETION_REPORT.md` … `M10_1_4_COMPLETION_REPORT.md`). **M10.4a** ran one isolated local restore drill successfully, re-run with recorded-commit selection (separate PostgreSQL 18, exact counts, sequences, closed-day financial match, backend startup, uploads over HTTP - see `M10_DRILL_REPORT.md`). Still open: scheduled backups and weekly/monthly promotion (M10.2b/c — unit templates exist but nothing is enabled; promotion is designed only; **M10.2a disk preflight is implemented and locally tested, with the peak corrected to
`3 × dump estimate + 2 × measured uploads archive + uploads on disk + 2 MiB` and an
inode check plus a post-capture tar-stream and inode re-check in M10.2a.3**), offsite queue (M10.3), clean-host drill (M10.4b), automated CI gate, and the decisions below (M10-01..05). **M8a.1** printing software delivered; hardware still pending. **M7b Windows 11 runtime acceptance completed** (see `WINDOWS_ACCEPTANCE_TEST_REPORT.md`).
**Purpose:** one visible list of decisions that block production activation.
Development continues as scaffolding around every item; nothing here blocks code
progress, tests, or deployment hardening.

| ID | Decision needed | Blocks | Owner | Status |
|----|----------------|--------|-------|--------|
| GST-01 | Applicable GST rate for food and beverage service, ITC position | Activating production rates and legally represented invoices | Restaurant + CA | Pending |
| GST-02 | SAC/HSN classification and rate per item group | Production tax mapping | Restaurant + CA | Pending |
| GST-03 | Place of supply for dine-in, takeaway, delivery (CGST/SGST vs IGST) | Invoice tax split | Restaurant + CA | Pending |
| GST-04 | Compliant invoice series, numbering format, and whether POS receipt is the tax invoice | Numbering activation and invoice template sign-off | Restaurant + CA | Pending |
| GST-08 | Pre-supply vs post-supply discount treatment and credit-note period | Discount and credit-note activation | Restaurant + CA | Pending |
| UQ-01 | Final product name, logo, and palette | Brand finalization (placeholder shipped) | Product owner | Pending |
| UQ-02 | Redistribution licence for a Devanagari font binary | Bundling a font file (system stack used for now) | Product owner + legal | Pending |
| HW-01 | Physical printer compatibility (Epson TM-T88VII / TM-m30III) and Devanagari raster output | Printing acceptance claim on hardware | Pilot site | Pending - software path hardened in M8a.1 (RAQM/font now asserted at image build); no hardware tested |
| HW-02 | Site survey: LAN, power, UPS, printer placement, terminal count | Final installation quotation and acceptance run | Pilot site | Pending |
| XP-01 | macOS runtime install verification | Cross-platform claim for macOS server | Dev team | Not tested - Docker Desktop assumed |
| XP-02 | Linux clean-host install verification (`install-local.sh` on fresh Ubuntu 24.04) | Cross-platform claim for Linux server | Dev team | Not tested - only CI validates containers |
| XP-03 | Physical second-device LAN access (tablet/phone) | Mobile client claim | Pilot site | Not tested - simulated with Host header |
| XP-04 | Docker Desktop auto-start on Windows host reboot | POS availability after power loss | Ops / installer | Manual: "Start Docker Desktop on sign-in" + Windows auto-login |
| XP-05 | ARM64 image build + test (Apple Silicon, RPi) | ARM64 server support | Dev team | Not tested - no multi-arch images published |
| M9-ACC-01 | Physical WAN-isolation acceptance at a restaurant site (login, orders, cash and split cash, KOT/receipt print, KDS, inventory, reports, day close, online methods off, recovery) | M9 "definition of done" and any offline-operation sales claim | Pilot site | Pending - procedure in `M9_2_1_FIELD_ACCEPTANCE_REPORT.md`; automated parts passed |
| M9-ACC-02 | Policy for browser site-data loss: keep the queue browser-only (with the staff warning now shipped) or add a second copy / print-before-sync rule | Operator SOP and the exact wording of the offline promise | Product owner | Pending - clearing site data provably destroys unsynced sales; product now warns |
| M9-ACC-03 | Stripe test-mode end-to-end run with real test keys (intent create, timeout, confirm) | Pre-pilot payment sign-off | Dev team + restaurant | Pending - idempotency covered by unit tests only |
| M10-01 | Accept RPO ≤ 24 h (nightly + day-close backup) or require PITR/WAL (< 1 h) | Backup design and the exact data-loss promise to the restaurant | Restaurant + product owner | Pending - create/verify implemented and one restore proved locally; RPO not yet promised |
| M10-02 | Offsite backup destination (S3-compatible endpoint, operator NAS, or none for pilot) and credential ownership | Offsite copy and disaster recovery beyond the same disk | Restaurant | Pending - `remote_backup` currently reports `not_configured` |
| M10-03 | Backup encryption key custody, rotation, and staff-turnover procedure | Ability to restore any backup at all | Restaurant + product owner | Pending - a restore used a drill key held outside the repo; losing the real key makes every archive unreadable |
| M10-04 | Minimum retention (proposal 14 daily / 8 weekly / 12 monthly) and the disk budget it implies | Pruning rules, disk sizing, and the `BACKUP_MIN_FREE_BYTES` reserve (default 512 MiB) | Restaurant | Pending - 14 verified complete-set daily implemented; weekly/monthly designed only; values and the reserve remain provisional |
| M10-05 | Who runs the monthly restore drill and signs the drill report | M10 "definition of done" and any backup guarantee | Restaurant + dev team | Pending - drill script and report template exist; owner not assigned |

Detailed GST evidence format and the full question set (including GST-05, -06,
-07, -09) are in `GST_CA_DECISION_REGISTER.md`.

**Rule:** no production GST rate, tax invoice, credit note, or filing claim is
activated until the relevant CA answer is recorded in writing. Development
fixtures and synthetic configs must stay clearly labelled non-authoritative.
