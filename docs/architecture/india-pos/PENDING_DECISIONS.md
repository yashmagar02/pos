# India POS - Pending Decisions

**Updated:** M8a.1 (printing software delivered; hardware still pending). **M7b Windows 11 runtime acceptance completed** (see `WINDOWS_ACCEPTANCE_TEST_REPORT.md`).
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

Detailed GST evidence format and the full question set (including GST-05, -06,
-07, -09) are in `GST_CA_DECISION_REGISTER.md`.

**Rule:** no production GST rate, tax invoice, credit note, or filing claim is
activated until the relevant CA answer is recorded in writing. Development
fixtures and synthetic configs must stay clearly labelled non-authoritative.
