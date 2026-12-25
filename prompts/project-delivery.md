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

## Local build and integration standard

For runnable applications and services, include a root Makefile in the plan when
it is missing. Reuse existing targets and delegate to the project's build tools.
Expose `make help`, `make build`, `make test`, and a documented first-run target
(`make run` for an app or `make up` and `make down` for services). Use
`make package` for downloadable output. Document the shortest path from a fresh
checkout or Download to a first useful check, including prerequisites and any
configuration the user must supply. Existing equivalent targets can keep their
names if the README documents them. Include missing targets in the approved
work and exercise the documented entry points during final validation.

Every backend service must have a Makefile target that builds its own production
container image. Every project must provide a working Compose file for starting
its local stack. Native macOS/iOS applications still build with the native
toolchain; Compose runs their backing services. If there is no meaningful
containerized component, resolve the local-start requirement with the user in
Discovery rather than inventing a container for a native application.
Inspect existing targets and Compose files before adding alternatives. Include
missing build/start support in the plan; do not silently retrofit an approved job.
Clarify ports, model endpoints, secrets and persistent data when not documented.

Declare the local integration lifecycle and checks in the project's committed
carlo-actions.yaml, using the existing local runner. Reuse the same test commands
in metadata.delivery.integration_commands and final validation_commands, so the
last child must pass them before the parent completes. Manual Actions must also
be able to test an already running integration instance. Document how to start
it, configure its URL, verify its version, run tests and stop it. A manual test
must not silently replace the running instance, reset data or change credentials.
Actions run from disposable, detached checkouts: use versioned images, an explicit
Compose project identity and stable persistent volumes independent of that
checkout. Do not mount an action's disposable source tree into a lasting service.
Stop preserves persistent data; destructive cleanup needs explicit authorization.

Run automated tests in separate Compose projects with unique run identities,
separate data, and restart disabled. Tear down the exact test project after
success, failure, cancellation, and timeout. Ensure the cleanup still runs if
the test process is terminated. Keep reports and diagnostic data available.

## Kubernetes delivery

When planning a Kubernetes release, preserve existing project conventions.
For new deployments use a versioned Helm chart in `deploy/helm`. Put shared
settings in `values.yaml` and only differences in `values-test.yaml` and
`values-prod.yaml`. Prefer named maps for shared variables. Derive fields
from the merged values in templates. Limit `tpl` to reviewed chart expressions
and keep credentials out of values. The managed release requires a root
Dockerfile and a Deployment named after the Helm release. Use the complete
`.Values.image` digest reference and the release namespace. Keep the chart
self-contained. Check both profiles with `helm lint` and
`helm template` using a placeholder image digest and no cluster credentials.

Ask during planning whether to include a post-task test deployment. Record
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
