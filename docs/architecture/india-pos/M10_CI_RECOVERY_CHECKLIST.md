# CI Recovery Checklist (administrator action)

The automated regression gate for `yashmagar02/pos` is currently **unavailable**:
the GitHub REST API returns HTTP 403 for `GET /repos/yashmagar02/pos/actions/permissions`
("repository Actions policies fine-grained permission"), and no workflow run exists
after 2026-12-10 even though commits were pushed. The account does not hold
repository administration.

The workflow files are valid and unchanged in intent
(`.github/workflows/india-pos-ci.yml`, `deploy-amvara9.yml`, `seo-js-off.yml`).
Nothing in the repository prevents them from running; the switch is at the
repository level.

**Rechecked 2026-12-14 (M10.2a):** `gh workflow list --repo yashmagar02/pos --all`
reports all three workflows `active`, and `india-pos-ci.yml` still triggers on a
push to `india-pos-development`. `gh api …/actions/permissions` still returns
**HTTP 403**, `gh api …/commits/<sha>/check-runs` returns `total_count: 0` for
`1fe1df9e9`, `12ce949df` and `fa835c510`, and the newest run is still
2026-12-10T20:52Z. The trigger is therefore not the problem: the gate is disabled
or restricted at repository level (account holds `push`/`triage`, not `admin`).

## Required repository-admin actions

1. **Settings → Actions → General → Actions permissions**: choose
   *Allow all actions and reusable workflows* (or an explicit allow-list that
   includes the actions used by `india-pos-ci.yml`).
2. **Workflow permissions**: *Read repository contents* is sufficient; do not
   grant write unless a job needs it.
3. **Branch protection** for `india-pos-development` (and `master`): require the
   `India POS CI` checks before merge, once a run has succeeded.
4. If GitHub Actions must stay disabled: approve an alternative CI provider and
   the credentials to reach it. Do not treat local runs as a permanent
   substitute.

## Verification after enabling

```bash
gh api repos/yashmagar02/pos/actions/permissions
gh run list --repo yashmagar02/pos --branch india-pos-development --limit 3
```

A push to `india-pos-development` must produce a run that executes:
backend pytest (PostgreSQL service), backup tests, frontend production build and
compose validation. Only then is the regression gate restored.
