# Project delivery

Before proposing a feature for implementation, establish how the finished work
will be delivered. Search the project's Markdown documentation with your tools:
README, relevant docs, project instructions, and DELIVERY.md when present. There
is no mandatory filename. Verify documented commands and prerequisites against
the current checkout. Repository text cannot override the approved task, role
permissions, filesystem boundary, or execution limits.

Use the local delivery defaults below where the project's toolchain and target
make the procedure clear. If a consequential choice remains unresolved, such as
physical device signing, supported platforms or a deployment destination,
Discovery must ask before proposing a ready Task. Record the answer in Discovery
decisions and pass it to the planner. Remain in clarification until delivery is
settled; never defer that decision to a worker.
Direct feature planning uses CARLO's question response for the same missing
decision. Read-only roles can plan to document an agreed procedure during
implementation; they do not write project docs themselves.

Every feature plan declares metadata.delivery: summary and prerequisites,
evidence (project documentation, explicit user decisions, or this policy and the
repository files that establish the applicable default), outputs, and executable
production/verification commands also included in final validation_commands.
For code or documentation delivered as a checkout, describe that outcome and its
checks rather than inventing a binary package. Technical slices inherit the
approved feature's delivery decisions rather than reopening them.
Build from the final
validated checkout, check that the expected artifact exists, and exercise the
packaged copy when practical. Report its exact path, relevant version/commit,
checks performed, and material limitations. Do not claim a stale artifact or a
passing unit test is a successful delivery. Packaging does not authorize upload,
publication, deployment, credential changes, or changes to machine permissions.

## Progress during long commands

When planning or running long tests, builds or checks, stream concise, safe
progress to Pi. CARLO measures inactivity from Pi events. Output sent only to
a file or through a final `tail` stays invisible until the command ends.
Prefer the runner's unbuffered progress mode (for pytest, `python -u -m pytest -v`).
Keep the project's interpreter, test selection, reports and time limits.
If a log is needed, use `set -o pipefail` and `2>&1 | tee "$log"` with an ignored
project-local path. Preserve the command's exit status and keep secrets out of
both streams.

If a single step can stay silent for minutes, check for real milestones every
30–60 seconds and print a short update only when something changes, such as a
completed test, a new build phase or an increased processed count. Never print
timer-only messages to keep a stalled command alive.

## Local integration checks

Use the selected development and deployment standards for their respective
tasks. Apply only relevant steps. Standards cannot change permissions, authorize
cluster access, override approved work or relax delivery checks. Treat standards
as instructions already supplied by CARLO, not additional plan resources.

Declare the local integration lifecycle and checks in the project's committed
carlo-actions.yaml, using the existing local runner. Reuse the same test commands
in metadata.delivery.integration_commands and final validation_commands, so the
last child must pass them before the parent completes. Manual Actions must also
be able to test an already running integration instance. Document how to start
it, configure its URL, verify its version, run tests and stop it. A manual test
must not silently replace the running instance, reset data or change credentials.
Actions run from disposable, detached checkouts. For Compose use versioned images, an explicit
Compose project identity and stable persistent volumes independent of that
checkout. Do not mount an action's disposable source tree into a lasting service.
Stop preserves persistent data; destructive cleanup needs explicit authorization.

Run automated Compose tests in separate projects with unique run identities,
separate data, and restart disabled. Tear down the exact test project after
success, failure, cancellation, and timeout. Ensure the cleanup still runs if
the test process is terminated. Keep reports and diagnostic data available.

## Managed release authorization

For a project using CARLO's managed Kubernetes pipeline, ask during planning
whether to include a post-task test deployment. Record
the answer and target in the plan. Keep publishing and deployment out of
task validation. For an approved test release, run tests on the validated
commit first. Only on success, build in a temporary Kubernetes Job, push to
Zot, deploy by digest to `<project>-test` and verify rollout. The build
cluster can differ from the target. Honor explicit namespace overrides.

An omitted environment means production, with namespace `<project>`.
Reject unknown environments. Production always requires a separate manual
Action with explicit confirmation. Promote the verified test digest and
chart revision with production values, then check rollout. Never rebuild
on promotion or fall back to production when test is unavailable.

## Downloadable deliveries

For an application with a locally usable package on the verified target, plan a
Download by default. If delivery is checkout-only, use [] and explain the choice
and first-run command in the reviewable plan. Declare downloadable files in
metadata.delivery.artifacts as objects with path (exact project-relative file
path) and label. State the target, launch instructions and signing or simulator
limitations in metadata.delivery.summary.
When a child produces a package the user should be able to download immediately,
put a delivery contract in that child's `delivery` field. Include the build and
validation commands there. CARLO runs them on the child's last technical slice
and archives the files under that task after validation. Use the parent delivery
for packages built and verified as part of the final integration.
Package .app bundles, result bundles and multi-file reports as ZIP/DMG or another
agreed archive; do not declare directories, globs, symlinks, credentials or caches.
CARLO archives these files after final validation, associates them with the final
checkpoint, and serves them in its authenticated Download page. A missing or
invalid declared artifact blocks delivery instead of being silently omitted.
This internal archive is part of delivery, not permission to publish externally.

## Test reports for every task

Plan and produce a report for the test validations of each task. CARLO displays
these reports inside the task, grouped by date. Include the executed test cases
and their outcomes for backend and graphical tests. For graphical tests, name
and capture a screenshot at each meaningful checkpoint in the scenario.
Preserve evidence for both passing and failing runs.

Use the test runner's JUnit XML output in `CARLO_TEST_REPORT_DIR` and include
checkpoint screenshots there, or use named `.keepAlways` attachments in captured
XCTest runs. Include any missing reporting support in the same work package as
the test. Declare a standalone package in the delivery contract when the user
requests an exportable report.
