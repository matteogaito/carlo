# CARLO v3

**Coding Agent Runtime Lifetime Orchestrator** — slow but relentless.

CARLO plans coding goals through Pi, waits for user approval, then executes one
implementation globally until local validation passes or human input is needed.
PostgreSQL owns lifecycle state; Git owns source changes and checkpoints.

Pi owns repository exploration, code interpretation, planning, and implementation.
CARLO supplies the goal, configured skills, approved contracts, file guidance,
and model limits, then manages task state, execution, validation, and checkpoints.
It does not parse source or resolve symbols to assemble code excerpts. Plans are
organized around verifiable behavior; the implementation context is a capacity
constraint, not a fixed number of source tokens per task.

## Current vertical slice

- Git-backed projects and permanent IDs such as `CAR-1`;
- concurrent repository-aware Brief/Plan sessions through Pi using the bundled
  `carlo-planning` skill;
- persistent repository-aware Discoveries through Pi RPC, with complete chat
  and tool transcript, structured findings/decisions, restart recovery, and an
  atomic `MEMORY.md` projection;
- direct creation of one or many ordinary Tasks from Discovery proposals;
- focused planner questions for Tasks whose goal is not yet sufficiently clear;
- explicit Plan and Plan Amendment approval;
- one globally serialized implementation via PostgreSQL advisory lock;
- one parent-task branch checked out directly in the registered project, with
  validation-linked checkpoint commits shared by its sequential subtasks;
- progress-aware retries, repeated-loop detection, GPT-profile escalation;
- restart recovery from persisted task, attempt, Git, and validation state;
- failed-task Rework from the original request, with fresh Pi planning on the
  same parent branch while preserving prior evidence;
- HTTP API, persisted WebSocket event replay, six-column React Kanban, Actions,
  and a streaming desktop/mobile Discovery chat;
- installable PWA with standalone mode, explicit frontend updates, offline app
  shell, and network-only API/chat traffic;
- in-application administrator login with durable revocable sessions;
- restart-safe Telegram notifications for informational and blocking events;
- encrypted, CARLO-managed OpenAI-compatible model providers, synchronized
  catalogs, proportional Pi compaction, and per-session runtime snapshots.

For now, a task becomes **Done when every approved local validation command
passes**. Strong final review, merge into `carlo-Dev`, and integration pipelines
are intentionally deferred.

## Requirements

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- PostgreSQL
- Node.js and npm
- Git
- the `pi` CLI; CARLO supplies model definitions and credentials to each session

## Local setup

```bash
createdb carlov3
createdb carlo_test
cp .env.example .env
# Replace the key placeholder with: openssl rand -base64 32
set -a && source .env && set +a
make install
make migrate
make bootstrap-admin
```

The databases already exist on the original development host. `carlo_test` is
destructive test-only storage; never point `CARLO_DATABASE_URL` at production.

After login, open **Settings → Models**, add each OpenAI-compatible endpoint,
and refresh its catalog. Under **Coding agents**, assign one concrete
`provider — model` pair to `plan`, `implementation`, `discovery`, and the other
profiles. There is no provider default; profiles without a concrete model
remain unconfigured.
Tasks have no model selector. Each execution uses the current configuration of
its coding-agent profile; escalation switches to the complete expert profile.
Task details show the agent and model actually selected, with recent changes.
Parent details also identify the child being executed.
Models need a reported context window or a context override before selection.
When output metadata is missing, CARLO uses up to 16,384 output tokens, capped
to fit smaller contexts. Per-model overrides take precedence.

Task details show estimated model API costs for new recorded calls, including
failed attempts, task planning and escalation. Parent totals include their
children. Estimates use the installed Pi pricing catalog and retain the applied
rates; missing prices remain unknown. Recorded calls with complete token counts
can recover missing estimates from currently installed rates, with a visible
recovery label. Hardware, electricity and unattached Discovery chats are
excluded. Calls from before usage recording began are not reconstructed.

CARLO encrypts provider keys in PostgreSQL using
`CARLO_CREDENTIAL_ENCRYPTION_KEY`. Never rotate that key without first
re-encrypting the stored credentials. Pi receives only the selected model in an
isolated snapshot below `CARLO_ARTIFACT_ROOT/pi-runtime/<session-id>`; the API
key exists only in the child process environment. Personal
`~/.pi/agent/models.json` and `settings.json` do not affect managed sessions.
Under **Coding agents → Global Pi packages**, register explicit `npm:` or
`git:` sources. CARLO installs them through Pi into immutable artifacts below
`CARLO_ARTIFACT_ROOT/pi-packages`, refreshes unpinned sources weekly, retains
the previous version after a failed update, and sends one concise Telegram
summary. Global defaults are loaded by every profile and cannot be excluded
locally; each profile may add enabled packages. Standalone CARLO skills remain
separately selectable. Each Task records package versions loaded and skills
actually used by its Pi session.

Use separate terminals:

```bash
set -a && source .env && set +a && make api
set -a && source .env && set +a && make worker
make ui
```

Open `http://localhost:5173`. Add a project whose repository already has a
committed `carlo-Dev` branch. The Task flow is:

```text
Create Task → live Pi planning → zero or more focused questions → Brief/Plan review → explicit approval → ordered Tasks
```

Task creation starts planning automatically. The half-screen Task panel shows
repository activity over WebSocket, renders Goal, Brief, and Plan as Markdown,
and can be resized from its left edge. Closing it does not cancel or delete the
Task; its state and planning activity remain available from the Board.

When an approved plan contains implementation tasks, CARLO creates one real
Task card for each item and runs them strictly in order. Every child gets a
fresh Pi context and starts from the previous child's validated checkpoint; the
hidden parent completes only after all children complete. A context-limit error
stops the affected child instead of retrying the same oversized prompt.

When parent execution starts, before the first child's technical plan, CARLO
creates a `start task: TASK-ID` commit from the
current checkout, including tracked edits and non-ignored new files. Its SHA
is retained separately from validated checkpoints. Parent feature planning reads
the current checkout; queued plans do not prepare branches ahead of execution.

New plans hand each child a bounded work package with suggested files and verification.
File-scope changes, declared deviations and schema-valid technical revisions
produce warnings instead of approval blockers. The parent task detail collects
them with their originating child and attempt or revision, independently of the
recent activity limit. Validation still decides whether execution succeeds.
Each validation command is limited to 30 minutes. A timeout terminates its
process group and is recorded as a failed check for the normal retry flow.
Validation logs are available through diagnostics while commands are running;
stopping a task also cancels its active validation process group.
After a timeout, the same command on unchanged files is skipped and reported
back to Pi for a concrete correction. Whitespace or quoting changes do not
count as a different command. Logs from earlier runs remain available.
Session metrics are
available in the task detail. For old-format subtasks, use
`POST /api/tasks/{id}/regenerate-plan` and approve the new revision; completed
siblings and earlier plan revisions remain untouched. Set
`CARLO_PI_REQUEST_DIAGNOSTICS=true` only when tracing request structure: it logs
roles, lengths, hashes, tool count and safe parameters, never message contents.

## Discoveries

Use **Discoveries** when the change is not clear yet. Pick a project and start a
conversation; Pi can inspect the repository, Git history, logs, and declared
diagnostic commands, but the bundled extension blocks source writes, commits,
destructive shell syntax, and undeclared commands. Discovery turns run beside
Task execution and Actions. While Pi works, the chat shows its current safe
repository activity—such as the file being read or command being run—without
exposing reasoning or raw tool output. The central chat and right-side Context
panel remain the primary desktop layout.

PostgreSQL preserves the full user/assistant/tool transcript and structured
state. Pi's resumable JSONL lives below `CARLO_ARTIFACT_ROOT/pi-sessions`; CARLO
also writes `CARLO_ARTIFACT_ROOT/discoveries/<id>/MEMORY.md` atomically. After a
restart, running turns return to the durable queue and reuse the same Pi session
identity. CARLO keeps at most three live Pi Discovery processes per project and
evicts only the least-recently-used idle process.

When the conversation has produced a concrete change, Pi prepares each Task's
self-contained megaprompt, Brief, Plan, structured phases, and validation
metadata while the repository context is still available. The Context panel
previews that handoff. **Create Ready task** or **Create all Ready tasks** is the
user's approval: CARLO persists the approved plan and queues the Task directly,
without repeating planning. Incomplete proposals cannot be created. Closing a
Discovery archives it read-only; it is not deleted.

The runtime uses [`skills/carlo-discovery`](skills/carlo-discovery/) for the
conversation contract. [`skills/carlo-ui-design`](skills/carlo-ui-design/)
stores CARLO's durable visual reference and UI rules for later Pi-driven work.

## Verification

```bash
set -a && source .env && set +a && make test
```

The suite uses real PostgreSQL advisory locks and temporary Git repositories.
Provider calls use deterministic fakes; the installed Pi boundary has a separate
smoke check because model access may require credentials and incur cost.

## VPN production setup

CARLO can serve the built React application itself, so Nginx is optional for
the initial HTTP-over-VPN deployment.

```bash
cp .env.production.example .env.production
```

Edit `.env.production` and replace every `CHANGE_ME`, `VPN_IP_OR_HOSTNAME`, and
`/ABSOLUTE/PATH`. `CARLO_APP_ORIGIN` must exactly match the URL opened in the
browser. Generate `CARLO_CREDENTIAL_ENCRYPTION_KEY` with
`openssl rand -base64 32`. Then install, migrate, bootstrap the only
administrator, and build:

```bash
set -a && source .env.production && set +a
make install
make migrate
make bootstrap-admin
make build
```

After bootstrap, remove the real value of `CARLO_BOOTSTRAP_ADMIN_PASSWORD` from
the populated file; CARLO never changes an existing administrator implicitly.

Run the API and worker as two separately supervised processes:

```bash
set -a && source .env.production && set +a && make prod-api
set -a && source .env.production && set +a && make worker
```

Open the configured VPN URL. The API, SPA, and WebSocket share the same origin.
When HTTPS is added, change the origin to `https://...` and set
`CARLO_COOKIE_SECURE=true`.

The built frontend is a PWA. On iPhone/iPad choose **Share → Add to Home
Screen**; on supported desktop browsers use the install action in the address
bar. Dynamic `/api` traffic, WebSockets, and Discovery chat are never served
from the service-worker cache. When a new frontend is available CARLO shows an
explicit **Update now** banner instead of refreshing during a conversation.

### User deployment

On macOS and Linux the complete production setup runs without root privileges
in the current user's session. macOS uses one Aqua `LaunchAgent`; Linux uses
one `systemd --user` service. `carlo-service.sh` supervises the API and worker
processes together:

```bash
make deploy
make status
make logs
```

Logging defaults to `LOG_LEVEL=INFO`. For diagnostics, set `LOG_LEVEL=DEBUG` in
the protected production environment and rerun `make deploy`. API,
worker, orchestration, and provider logs then include debug messages. Pi
launches also log their safe command line and write
`instruction.md` plus an executable `replay.sh` under
`~/.local/var/carlo/artifacts/pi-runtime/<session-id>/`. Replay it as the
deployment user:

```bash
~/.local/var/carlo/artifacts/pi-runtime/<session-id>/replay.sh
```

The replay never contains the provider secret. For a keyed provider, export
`CARLO_PI_MODEL_API_KEY` in that shell first. Set `LOG_LEVEL=INFO` again after
diagnosis; planning prompts are intentionally preserved in its runtime bundle.

On first deployment, `.env.production` is copied to
`~/.config/carlo/.env.production` with mode `600`. Later deployments preserve
that file. `make deploy` installs dependencies, builds the UI, migrates
PostgreSQL, bootstraps the admin, and starts both services. The PostgreSQL role
and database must already be accessible to the deployment user. If the
encryption key is missing or still a placeholder, deployment generates it once
in that protected file. Existing real keys are never changed.

```bash
make undeploy
```

On macOS the services start at graphical login. On Linux they start with the
user's systemd session; unattended boot before login additionally requires
systemd lingering, configured separately by the machine administrator.

Undeploying stops and removes only the service definitions. Application files,
configuration, PostgreSQL data, artifacts, and logs are preserved.

### Telegram

Create a bot with BotFather, send that bot one message, and put its token and
your single destination chat ID in `.env.production`. `CARLO_TELEGRAM_LEVEL=all`
sends informational and blocking events; use `blocking` for intervention-only
messages. Placeholder values disable Telegram cleanly. Delivery uses Telegram's
official HTTPS `sendMessage` API, is deduplicated across restarts, and never
blocks task execution.

Approving a plan sends one summary with the number of tasks created. Automatic
child creation and approval remain in the event history without separate
Telegram messages; execution and failure notifications still follow the level.

## Runtime shape

```text
React PWA ──HTTP/WebSocket──> FastAPI ──SQLAlchemy──> PostgreSQL
                              │                      │
                              └── persisted events ──┘

async worker ──global DB lock──> one task ──> registered project checkout
                                      ├─────> Pi provider + isolated model snapshot
                                      └─────> local validation

async worker ──Discovery queue──> Pi RPC sessions (max 3/project)
                                  ├─────> read-only repository tools
                                  └─────> transcript + MEMORY.md
```

WebSocket delivery is resumable by event sequence. On restart the worker first
looks for an In Progress task, reconciles its stored checkout/checkpoint/stage,
and resumes it before considering Ready tasks. A task blocked on a Plan Amendment
freezes the implementation queue until the user approves it.

Design and implementation decisions are recorded in [`docs/superpowers`](docs/superpowers/).
