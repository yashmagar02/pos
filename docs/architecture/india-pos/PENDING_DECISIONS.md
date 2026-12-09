# India POS - Pending Decisions

**Updated:** M8a (printing software delivered; hardware still pending).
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

Detailed GST evidence format and the full question set (including GST-05, -06,
-07, -09) are in `GST_CA_DECISION_REGISTER.md`.

**Rule:** no production GST rate, tax invoice, credit note, or filing claim is
activated until the relevant CA answer is recorded in writing. Development
fixtures and synthetic configs must stay clearly labelled non-authoritative.
