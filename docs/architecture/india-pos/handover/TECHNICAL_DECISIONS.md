# Technical Decisions and Constraints - India POS

This file distinguishes accepted project decisions from behaviors verified in current source and from unresolved questions. See the linked ADRs under `docs/architecture/india-pos/adr/` for the complete rationale.

## Accepted decisions to preserve

| Decision | Why it exists | Current source status / guardrail |
|---|---|---|
| Reuse the upstream POS rather than rewrite it | Minimize divergence and preserve mature order, staff, inventory, and reporting behavior. | Preserve existing modules unless the India requirement cannot be met additively. Phase 1 architecture report, §4.3. |
| One restaurant per commercial installation, while retaining tenant model | Avoid a broad and risky de-tenancy rewrite; simplify first pilot operations. | ADR-0001 retains tenant root and application-level tenant filters; no PostgreSQL RLS. Contract tests for tenant-scoped endpoints remain a required follow-up. |
| Application-level tenant isolation for pilot | RLS integration with pooled sessions is a separate security project. | No RLS is an accepted tradeoff, not proof every endpoint is correctly scoped. Test cross-tenant access explicitly. |
| Separate India GST domain from legacy `Tax`/VeriFactu | Legacy code carries country-specific assumptions and defaults; India tax must not mutate Spain behavior. | ADR-0002 calls for additive GST tables/models. None were found implemented at the audited SHA. Do not route India tax through legacy behavior. |
| Integer minor-unit money; retain `*_cents` field names | Preserve upstream integer arithmetic and reduce widespread churn; INR uses paise at the boundary. | ADR-0008 says enforce INR at provider/document boundaries. Current tenant update accepts any three-letter ISO-like code; enforcement is missing. Do not treat formatting as enforcement. |
| Local server authoritative; WAN loss must not stop core cash operation | Local network operation is the target; cloud-first would not reliably support printing/numbering. | ADR-0004 and M9 queue support cash orders only. Do not queue card-provider intents while WAN is absent. Browser storage loss remains a known data-loss risk. |
| Server determines payment amounts | Prevent client amount tampering. | Existing Stripe flow compares selected lines/amounts with server-calculated totals (`back/app/main.py` around 19664-19708). Preserve this when adding providers. |
| Customer owns infrastructure and relevant credentials | Customer-owned operations and data are part of the product promise. | M10 offsite provider/key custody and onboarding are undecided; do not assume centrally held keys or accounts. |
| Backup must fail closed and remain verifiable | Avoid publishing incomplete or unencrypted backup sets. | `backup-create.sh`, `backup-verify.sh`, and `backup-preflight.sh` implement local safety checks. This does not equal offsite/clean-host DR. |
| Hardware claims require physical evidence | Software simulation cannot establish print quality or printer compatibility. | M8 report and hardware checklist require actual models/paper/network acceptance. |
| AGPL-3.0 compatible commercial model | Selling installation/support is allowed in principle, but source obligations remain. | Root `LICENSE` is AGPL-3.0; ADR-0007 requires source offer, notices, and legal review. No legal conclusion or release mechanism is established by this audit. |

## Alternatives previously rejected

- Removing tenant IDs or migrating to a database-per-tenant model for the pilot: broad rewrite and operational complexity without pilot benefit (ADR-0001).
- Introducing RLS immediately: connection-pool/session risk and a separate workstream (ADR-0001).
- Extending legacy Spain `Tax` with GST components: changes old semantics and risks incorrect Spanish/India behavior (ADR-0002).
- Storing GST only as JSON or calculating it only at report time: weak auditability and no immutable historical document model (ADR-0002).
- Full browser offline-first/CRDT architecture: unnecessary complexity for the local-server model (ADR-0004).
- Browser service worker as the only offline story: it cannot survive site-data clearing or reliably run background jobs (ADR-0004).
- Bundling a Devanagari font before licence decision UQ-02: current plan prefers system font stack until redistribution is approved; print image font licensing still needs inventory.

## Unresolved decisions that must not be invented

1. **GST-01/02/03/04/08:** applicable service rates and ITC; HSN/SAC; place of supply; invoice series/document status; discounts and credit-note treatment. Requires written restaurant/CA decisions.
2. **UQ-01/UQ-02:** final name/logo/palette and Devanagari font redistribution right. Requires product owner/legal input.
3. **HW-01/HW-02:** actual printer models, network/power layout, and site survey. Requires pilot site.
4. **XP-01/02/03/05:** macOS, clean Ubuntu, physical second client, and ARM64 support acceptance. Requires target machines/devices.
5. **M9-ACC-01/02/03:** WAN outage acceptance, browser data-loss policy, and Stripe test-mode E2E. Requires pilot/product/dev input and test keys.
6. **M10-01..05:** RPO/schedule, offsite destination, key custody/rotation, retention/disk budget, and restore-drill owner. Requires restaurant/product-owner decisions.
7. **M3/M4 boundary:** M3 implementation plan puts invoice/credit-note service and reporting under M3 while roadmap defines M4 as invoicing. Reconcile before estimating or coding.
8. **CI access and release checks:** repository administrator must clarify/restore Actions access and decide required checks.
9. **AGPL/trademark/third-party licences:** professional legal review before commercial distribution/network service.

## Decisions made during the audit/handover

- The audit remained read-only. The handover is the separate documentation task authorized afterward.
- Credit remaining percentage is not exposed to this agent. Credit monitoring is **not active and is not claimed**. Handover work proceeds without a claim about remaining-credit level.
- The handover is written against the audited India branch and SHA. No branch switch is warranted because no `development` branch was found and the origin branch matched the audited SHA.
- Keep this folder as current execution-state documentation. For future major milestones, update current handover state and preserve dated snapshots only when historical state needs to remain available; avoid conflicting copies.
