# Action pipelines

## Existing boundaries and plan

1. Keep the existing administrator session, origin checks, Action queue, advisory lock, console and ordered steps. The existing catalog reads HEAD, which can move after approval. Trigger a managed test release from the final validated checkpoint in the task completion transaction. Preserve opt-out for old clients and keep the completed task immutable.
2. Store typed resources in PostgreSQL with the existing credential cipher. Keep only IDs and non-sensitive choices in project policies. Resolve global defaults and project overrides at approval, then reject changed credentials or destinations before side effects. Keep kubeconfigs self-contained and out of project worktrees.
3. Delegate GitHub workflow semantics to act for explicit manual runs from committed files. This avoids implementing expressions, dependencies, third-party actions and artifact protocols. Docker and hosted-runner differences matter. Keep native commands and SSH Actions available. A project workflow must never receive the managed deployment credentials.
4. Implement a bounded release path independent of Docker on the worker. Run make test, send a clean Git snapshot to a temporary rootless BuildKit Job, publish to Zot, capture its digest, and deploy the versioned Helm chart. Check rollout and image. Only a separate confirmation on a successful test run can create a production release. Never replay an interrupted deployment automatically.
5. On failure open a linked Discovery to review a correction with redacted evidence. Use the existing plan approval path to authorize a new test release. Never include a production authorization in a repair.
6. Extend the Actions view in both languages. Keep the existing Inter typography, white panels, pine controls and fault indicators. Use compact left-aligned rows for resources and destinations, with the selected release and digest alongside execution history.
7. Verify migrations, resource isolation, approval boundaries, failure and cancellation, rendering, UI and simulated cluster commands. External deployments require separate authorization and an actual target.
