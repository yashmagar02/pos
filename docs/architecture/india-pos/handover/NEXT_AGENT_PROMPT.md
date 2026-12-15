# Prompt for the Next India POS Agent

You are continuing work on the India POS repository. Start with **context acquisition and independent verification**, not a major feature implementation.

## Read first

Read these files before changing anything:

1. `docs/architecture/india-pos/handover/CURRENT_TASK_HANDOVER.md`
2. `docs/architecture/india-pos/handover/IMPLEMENTATION_STATE.md`
3. `docs/architecture/india-pos/handover/TECHNICAL_DECISIONS.md`
4. `docs/architecture/india-pos/handover/TESTING_AND_VALIDATION.md`
5. `docs/architecture/india-pos/handover/NEXT_AGENT_PROMPT.md`
6. Relevant ADRs, `PENDING_DECISIONS.md`, the current milestone plan, and the source files named by the handover.

The handover describes an audit and does not authorize GST implementation. It is evidence to verify, not a substitute for inspecting the live checkout.

## Independent verification checklist

Before coding:

1. Inspect the actual repository path, `git status --short --branch`, `git rev-parse HEAD`, branch tracking, and remotes.
2. Confirm the five handover files exist and compare their state claims to the current repository.
3. Identify any modified, staged, untracked, ignored, or generated files. Preserve user work and do not clean/reset it.
4. Re-check current origin SHA and CI/check-run state. Do not assume the Dec 15 snapshot remains current.
5. Confirm any database or service state only if necessary and safe; do not reset, seed, migrate, deploy, or stop services merely to inspect handover status.
6. Inspect source and tests for the exact issue being worked on. Do not rebuild functionality the repository already has.
7. Preserve existing ADR boundaries, compatibility, and current data. Avoid unrelated refactoring.

## Exact first engineering step

After this verification, the recommended first engineering task is **restore a trustworthy CI gate on `india-pos-development`**. Check Actions access with the repository administrator, then obtain a workflow run for the current branch tip. Do not claim CI restoration until a current-SHA run succeeds.

**Acceptance criteria:**

- The repository administrator confirms Actions is enabled/usable or explicitly chooses a replacement CI provider.
- The configured backend/migration, frontend production build, Compose, print-agent, and i18n checks run against the intended branch tip.
- Failures are reproduced and fixed or documented with evidence; no historical run is described as current validation.
- Required status checks/branch protection are recorded by the repository owner.

If administrator access is unavailable, document the exact permission/blocker and proceed only with independently safe work authorized by the user. Do not spend the task inventing a CI workaround that changes project configuration without a clear decision.

## Product work after CI

1. Obtain written CA decisions for GST-01, GST-02, GST-03, GST-04, and GST-08.
2. Reconcile the overlap where `M3_IMPLEMENTATION_PLAN.md` includes invoices/credit notes/reports but the roadmap calls invoicing M4.
3. Only then implement M3 additively, with synthetic fixtures explicitly marked non-authoritative.
4. Keep India GST isolated from the legacy tax/VeriFactu path; test non-India regression behavior.
5. Do not choose production rates, ITC treatment, HSN/SAC, place of supply, invoice numbering, discounts, or credit-note treatment without the recorded CA decisions.

Parallel acceptance work can cover clean Ubuntu host installation, physical printer tests, restaurant WAN outage, and customer-approved backup/DR decisions. These tracks require appropriate hosts, hardware, site access, and owners.

## Engineering rules

- Implement incrementally and preserve backward compatibility.
- Keep changes scoped; avoid unrelated refactors.
- Run the relevant tests for every meaningful application change, and follow repository-specific frontend build-log/smoke-test requirements.
- Update documentation alongside implementation and distinguish planned, coded, tested, runtime-accepted, field-tested, customer-approved, and production-accepted states.
- Never claim completion without current evidence.
- Do not use invented GST assumptions or treat historical test reports as current results.
- Follow the repository's current branch, commit, secret-scanning, and no-agent-attribution instructions. Re-check the actual instructions before creating commits or pushes.
- If the coding environment exposes a reliable credit indicator, honor the user's 5% stop rule. If it does not, do not claim monitoring is active; stop starting new work whenever remaining capacity is uncertain and preserve a truthful handover.
