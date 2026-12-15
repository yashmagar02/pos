# India POS Frontend Dependency Security Remediation

**Date:** 2026-12-15 (Asia/Calcutta)
**Repository state at start:** `india-pos-development`, `c49be12702f118f91fe25a991ee307e13f51e3d9`
**Scope:** Investigate and patch the four production-tree npm advisories. No GST, backend, database, or unrelated changes.

## Result

The production dependency audit went from **4 advisories (2 high, 2 moderate)** to **0** after four compatible transitive package resolutions were pinned in `front/package.json` and `front/package-lock.json`. The full dependency-tree audit went from **33** to **29** (now 19 high, 9 moderate, 1 low); the remaining findings belong to the broader development/test dependency tree and need separate triage.

The production Angular static build passed. The built Nginx image served the application successfully (`/` redirected and `/en/` returned HTTP 200), and the final image contains no `node_modules`. Angular test bundles compiled, but Karma could not execute specs because the builder container has no Chrome binary. Thus the unit suite has **not passed** and remains required before release.

## Findings and remediation

All four packages were transitive. Resolved versions are set as npm overrides, which preserves the existing Angular 22 and Express 5 versions and avoids broad dependency upgrades.

| Package/path | Before → after | Advisory / fixed version | Compatibility and exposure |
|---|---|---|---|
| `express@5.2.1` → `body-parser` | `2.2.2` → `2.4.0` | [GHSA-v422-hmwv-36x6](https://github.com/advisories/GHSA-v422-hmwv-36x6) (fixed 2.3.0); [GHSA-27r3-jxmh-p828](https://github.com/advisories/GHSA-27r3-jxmh-p828) (fixed 2.4.0) | Express requests `^2.2.1`, so 2.4.0 is within the declared 2.x range. This is the parser used by Express/Angular SSR dependency code. Its updated transitive packages include `content-type` 2.x and `type-is` 2.1; application request parsing regression tests are still needed. The shipped production image is static Nginx and does not contain Node modules or run this server. |
| `@angular/ssr` → `beasties`/`css-select` → `css-what` | `8.0.0` → `8.1.0` | [GHSA-4x64-245j-54h4](https://github.com/advisories/GHSA-4x64-245j-54h4), [GHSA-2xp8-p559-r942](https://github.com/advisories/GHSA-2xp8-p559-r942), [GHSA-9j36-46c5-8qff](https://github.com/advisories/GHSA-9j36-46c5-8qff) (fixed 8.1.0) | Parent ranges accept 8.x. Used in build-time critical CSS processing; the deployed Nginx image only contains generated browser assets. |
| `express` → `router` → `path-to-regexp` | `8.3.0` → `8.4.0` | [GHSA-j3q9-mxjg-w52f](https://github.com/advisories/GHSA-j3q9-mxjg-w52f), [GHSA-27v5-c462-wpq7](https://github.com/advisories/GHSA-27v5-c462-wpq7) (fixed 8.4.0) | Router requests `^8.0.0`, so 8.4.0 is within the declared 8.x range. It is in Express routing code, absent from the shipped static image. |
| `express` and `body-parser` → `qs` | `6.14.1` → `6.16.1` | [GHSA-w7fw-mjwx-w883](https://github.com/advisories/GHSA-w7fw-mjwx-w883) (fixed 6.14.2); [GHSA-q8mj-m7cp-5q26](https://github.com/advisories/GHSA-q8mj-m7cp-5q26) (fixed 6.15.2); [GHSA-4mjr-xmp4-gh2g](https://github.com/advisories/GHSA-4mjr-xmp4-gh2g) (fixed 6.16.0); [GHSA-6pq8-jhm2-2vcw](https://github.com/advisories/GHSA-6pq8-jhm2-2vcw) (fixed 6.16.1) | Express requests `^6.14.0`, and body-parser requests `^6.14.1`; 6.16.1 satisfies both. It handles query/form parsing in the Node server dependency tree; no Node server is deployed in the current static image. |

These versions are compatible by their parent semver ranges. That is not a substitute for behavioral regression coverage. The body-parser change has the broadest request parsing impact and merits focused integration coverage if/when the Node SSR server becomes a deployed runtime.

## Changes

- `front/package.json`: pin four transitive versions with `overrides`; body-parser is scoped to Express to avoid altering unrelated test-tool parsers.
- `front/package-lock.json`: update the four packages and their required nested dependency resolutions. No framework or direct dependency version changed.
- No application source, backend behavior, GST behavior, or data changed.

## Validation evidence

Commands were run in containers. The running development stack was not restarted or modified.

| Command / check | Result |
|---|---|
| Baseline audits from `front/`: `npm audit --package-lock-only --json`; `npm audit --package-lock-only --omit=dev --json` | Before remediation: full tree 33 (21 high, 11 moderate, 1 low); production tree 4 (2 high, 2 moderate). Reproduced from the prior verification. |
| `docker build -f Dockerfile.prod -t pos-front-validation:local .` | **PASS**, exit 0. Builder used `npm ci --ignore-scripts`; `ng build --configuration production-static` completed. |
| Audit in clean builder stage: `npm audit --json`; `npm audit --omit=dev --json` | After remediation: full tree 29 (19 high, 9 moderate, 1 low); production tree **0**. The full audit still exits nonzero because of remaining dev/test findings. |
| `npm ls body-parser css-what path-to-regexp qs --all --omit=dev` in clean builder stage | **PASS**; tree resolves `2.4.0`, `8.1.0`, `8.4.0`, and `6.16.1`. |
| `docker run ... pos-front-validation:local` attached to `pos2_net`; `nginx -t`; request `http://127.0.0.1:14282/` | **PASS**; Nginx config valid, no `node_modules` in final image, `/` redirected and `/en/` returned HTTP 200. Temporary validation container was removed. Existing app containers were left running. |
| `npm test -- --no-watch --browsers=ChromeHeadless` in clean builder stage | Test bundles **compiled**, then **execution blocked**: Karma reported “No binary for ChromeHeadless browser on your platform.” No specs ran; no pass is claimed. No browser was installed. |
| `docker compose -f docker-compose.yml -f docker-compose.dev.yml logs --tail=80 front` | Existing `pos-front` showed successful dev bundle generation and page reload; no Angular/TypeScript compiler error in the inspected tail. |
| `git diff --check` | **PASS** before report creation; rerun after staging the completed changes. |

An initial isolated Nginx smoke attempt without the Compose network failed its Nginx config test because the configured upstream hostname `pos-back` was not resolvable outside the network. The repeat on the existing `pos2_net` passed; this did not change the running services.

## Remaining work and release caveats

1. Run the Angular unit suite in a supported browser-enabled CI/container environment and record actual spec results.
2. Triage the remaining 29 full-tree findings separately; do not bundle broad dev-tool upgrades into this patch.
3. Keep the production audit tied to `front/package-lock.json` and run from `front/` (or an equivalent explicit lockfile target).
4. No current GitHub Actions run validates this local commit. The prior verification confirmed repository Actions were disabled and the connected account lacked administrator access; do not claim CI is green.

### Administrator request: enable the CI gate

Please enable GitHub Actions for `satisfecho/pos` (or identify the approved replacement CI service), then allow the `india-pos-development` branch workflow to run on the intended, published commit SHA. Actions execution is required because local container checks do not replace the repository's PostgreSQL migration/backend tests, print-agent image assertions, Compose validation, i18n check, and platform checks. A run against the exact current SHA is necessary so the results are attributable to the code being reviewed; a historical run on an older SHA is not evidence for this patch.

After Actions is enabled, configure branch protection/rulesets to require the `India POS CI` checks: `Backend tests + migrations (PostgreSQL)`, `Print agent image + RAQM/Devanagari`, `Frontend production build`, `Compose configuration validation`, and the workflow's i18n/repository validation jobs. Confirm the exact status-check names after the first successful run. Keep deployment (`Deploy to amvara9`) and SEO JS-off acceptance as separately controlled workflows rather than treating them as substitutes for the CI gate. Do not weaken workflow jobs to get a green result.

## Git state

At the time this report was written, the branch remained `india-pos-development`, local `HEAD` remained `c49be12702f118f91fe25a991ee307e13f51e3d9`, and origin remained at the earlier branch SHA. The only implementation files modified were `front/package.json` and `front/package-lock.json`; this report is the requested documentation change. No push was performed. Final status and commit state must be recorded after this report is staged/committed.
