# Testing and Validation Record - India POS Audit

**Audit date:** 2026-12-15
**Audited SHA:** `04d686a1ce28640437ac3d404b593286f638e0e9`

## Commands/checks actually run

| Check | Result | Evidence and limits |
|---|---|---|
| `git status --short --branch` and `git status --porcelain=v1 --untracked-files=all` | Clean before handover docs; branch `india-pos-development` | Does not establish database/runtime state. Re-run after this documentation task. |
| `git rev-parse HEAD`; `git branch -vv`; `git remote -v`; `git log --oneline --decorate --graph -60` | Completed | Identified audited SHA and history. |
| `git ls-remote origin refs/heads/india-pos-development` | SHA matched local `HEAD` | Read-only remote advertisement at audit time. |
| `git ls-remote upstream refs/heads/master` | Advertised `6abd3d2bccfbfef377dea9a7d04cbceddd577978` | No ancestry comparison/fetch against upstream. |
| `git fetch origin`; `git pull --rebase --autostash origin india-pos-development` | Completed; “Already up to date” | Performed before writing handover docs. No branch switch. |
| `node scripts/check-i18n-parity.mjs` | **PASS** | 4,124 English keys; Hindi and Marathi 99.9% coverage; no orphan keys, empty English values, or invalid JSON. Does not assess translation accuracy or completeness on user workflows. |
| `npm audit --package-lock-only --json` | Completed; 33 full-tree advisories: 21 high, 11 moderate, 1 low | Registry snapshot; full tree includes dev/test packages. It is not proof of production exploitability. |
| `npm audit --package-lock-only --omit=dev --json` | Completed; zero production advisories reported | Snapshot of the production dependency tree as resolved by current lockfile. |
| `git diff --check` | No output/errors | Ran before new handover docs existed. Run staged diff check before commit. |
| GitHub check-runs API for audited SHA | `total_count: 0` | Current commit has no check-run records visible. |
| GitHub workflow listing | India POS CI, deploy, SEO JS-off listed active | Workflow enabled status is not the same as a successful current run. |
| GitHub Actions permissions API | HTTP 403 | Account could not verify repository-level Actions policy. |
| `gh run list` | Latest listed run `48644841249`, Dec 10, 2026, old SHA, conclusion failure | Historical only; not current-HEAD validation. Report states macOS job cancelled. |

## Tests not run

No tests or operations that could alter runtime, database, or project state were executed. Specifically, this audit did not run:

- Backend pytest or migration tests.
- Angular unit tests or production build.
- Puppeteer/browser flows.
- Backup create/verify/restore tests.
- Shell lifecycle tests.
- Docker Compose rendering or container commands.
- Any migration, seed, reset, deploy, update, or restore command.
- Runtime smoke checks, service logs, or hardware acceptance.
- Current GitHub Actions run/re-run.
- `pip-audit` or Python dependency install.

The audit task explicitly prohibited modifying application/database/runtime state. No database, container, customer data, or credential was touched.

## Historical reports (not rerun)

- `docs/architecture/india-pos/M10_DEVELOPMENT_READINESS_REPORT.md` records a prior full backend run: **870 passed, 8 failed, 19 skipped**. The failures are classified there as edition-gated or order/state-dependent, but they were not reproduced in this audit.
- The same report records focused backup suites, a frontend build, container-based backup checks, and a local restore drill. Those are historical evidence, not current-HEAD test results.
- `M9_2_1_COMPLETION_REPORT.md`, `M9_2_1_API_SECURITY_AUDIT.md`, and `M8A_PRINTING_REPORT.md` record selected test results for their respective prior changes. No test was rerun here.
- `M7B_UBUNTU_ACCEPTANCE_REPORT.md` explicitly says NO-GO for actual Ubuntu acceptance. Windows/Docker Desktop and Linux container evidence are not host acceptance.
- `M10_DRILL_REPORT.md` documents same-host restore evidence and explicitly distinguishes it from clean-host recovery.

## Regression risks and required validation for next engineering task

1. Restore a current CI run on the development branch and resolve any failures without classifying them as harmless until reproduced.
2. For GST work, run migration tests on an isolated virgin PostgreSQL database and repeat migration idempotency; run approved worked examples and non-India tax regression tests.
3. For payments, test server-authoritative amount handling, idempotency, signature verification, replay/retry behavior, and test-mode E2E using non-production merchant credentials.
4. For local deployment, use a real clean Ubuntu 24.04 host with systemd and Docker Engine; inspect logs, reboot persistence, permissions, TLS, LAN access, and backup/restore.
5. For offline work, perform physical LAN/WAN isolation with two devices, a cashier workflow, print queue, synchronization recovery, and documented site-data-loss policy.
6. For printing, test each actual model and width with English/Hindi/Marathi, printer errors, reconnection, kitchen routing, and cash-drawer behavior if included.
7. For backup/DR, validate scheduled capture, retention, offsite upload/return, key custody, and a clean-host restore; same-host restore is insufficient.
8. For frontend code or dependencies, follow repository instructions to check the `pos-front` build logs and run relevant smoke/browser tests.

## Handover documentation QA

The five handover files are documentation-only. Before committing, inspect their diff and run `git diff --cached --check` after staging. No application test is required for Markdown content, but verify all five files exist, their paths are correct, SHA/status claims agree, and no secrets are present. If the project has a Markdown link/lint check that does not change files or access application state, it may be run separately; none was run as part of the audit.
