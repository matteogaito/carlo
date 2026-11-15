# Parent baseline and scope warnings

**Goal:** start a parent from a recorded commit of the current checkout; make technical scope divergences observable without stopping execution.

**User-approved design:** CARLO makes a start commit for the parent when execution starts, before the first technical plan of its children, including tracked changes and non-ignored new files. This is a baseline, never evidence of passing tests. Children retain freedom to adapt their implementation inside the registered project. File-scope changes, declared deviations and technical-plan revisions produce warnings attributed to the child on the parent. Tests, schema validation, filesystem sandbox and explicit missing-decision/credential blockers remain effective. CARLO does not interpret source or natural-language equivalence.

**Implementation:** use existing Git, Event and PlanRevision infrastructure; no dependency or database migration. Keep the baseline in a parent event and reuse it across retries. Existing/discovery tasks without a baseline establish one before their first implementation. Parent warnings have durable event payloads and a visible section in task detail. Technical revisions validate schema and record changed contract fields, then continue automatically; parent acceptance criteria remain preserved.

**Review focus:** pre-existing commits and dirty files; repeated planning and recovery; malformed/outside-project package paths; committed and pending writes outside the suggested file list; warnings surviving a busy activity stream.

## Tasks

- [x] Replace blocking file-scope and declared-deviation handling with child/parent warnings; prove validation/checkpoints still run for committed and pending changes.
- [x] Accept schema-valid technical revisions independently of text equality or file-list differences; retain original parent criteria and record divergence details. Prove accent-only changes and added files continue, malformed packages do not.
- [x] Add a start commit of the current tree and durable baseline at execution start before technical planning. Prove dirty/untracked/ignored behavior, restart reuse and an inherited older branch change is not attributed to the new child.
- [x] Show warnings in parent task detail with child, attempt/revision and changed files/fields; update Pi instructions, README and CODE_INDEX.
- [x] Run backend, frontend and extension suites plus build; request independent review. No production deploy/restart or PhotoDigger edits.

## Execution notes

The current workspace contains earlier user-authorized changes. Preserve those changes and implement inline here; do not commit the entire workspace or move it to another checkout.

Timing clarification communicated to the user: keep initial feature planning read-only; create the parent start commit under the existing implementation lock immediately before the first technical plan. Preparing branches while multiple parent plans are queued would fork them before earlier parent work has completed. This follows the user's request for the first subtask planning step to establish the starting point.

Independent review found three gaps; each was reproduced with a failing test. Fixes preserve both old and current branch histories when reworking a parent from another checkout, run validation even when already-present code produces no fresh diff, and save revision/child warning/parent warning atomically. The start commit always snapshots the current files; old branch contents are not substituted.

Validation: 363 backend tests, 48 frontend tests and 11 extension tests passed; frontend production build and git diff --check passed. No deployment, production task restart or PhotoDigger source changes.
