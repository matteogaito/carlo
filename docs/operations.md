# CARLO operator guide

[Quick start](../README.md#quick-start) · [Architecture](architecture/provider-agnostic-role-orchestration.md)

## Configure models and agents

After login, open **Settings → Models**, add each OpenAI-compatible endpoint,
and refresh its catalog. Under **Coding agents**, assign one concrete
`provider — model` pair to `plan`, `implementation`, `discovery`, and the other
profiles. Each profile needs a concrete model before it can run.
CARLO resolves the current catalog profile for new job assignments. The Advisor
diagnoses failures and the Expert handles escalated implementation. Existing Pi
sessions retain their effective configuration. Changed or incomplete legacy
snapshots require a new job and session. Discovery records new session
assignments when its profile changes.
Task details show the agent and model actually selected, with recent changes.
Parent details also identify the child being executed. Configuration identities,
runtime durations/retries and actual verification outcomes remain visible.
Optional profile execution limits control attempts, escalations, tool calls and
per-job USD cost without provider-based routing. Empty fields inherit current
limits. A monetary cap applies when configured. Cost caps require known rates,
stop further activity after recorded cost reaches the cap, and cannot undo an
already incurred charge.
The diagnostic profile is named **Advisor** (`advisor` in the catalog). Context
and execution limits are always expanded in profile settings.
Models need a reported context window or a context override before selection.
When output metadata is missing, CARLO uses up to 16,384 output tokens, capped
to fit smaller contexts. Per-model overrides take precedence.

Task details show estimated model API costs for new recorded calls, including
failed attempts, task planning and escalation. Parent totals include their
children. Explicit provider-reported charges retain their provenance. Estimates use the
installed Pi pricing catalog and retain the applied rates. Missing prices remain
unknown regardless of endpoint location. Recorded calls with complete token counts
can recover missing estimates from currently installed rates, with a visible
recovery label. Hardware, electricity and unattached Discovery chats are
excluded. Calls from before usage recording began are not reconstructed.

CARLO encrypts provider keys in PostgreSQL using
`CARLO_CREDENTIAL_ENCRYPTION_KEY`. Never rotate that key without first
re-encrypting the stored credentials. Pi receives only the selected model in an
isolated snapshot below `CARLO_ARTIFACT_ROOT/pi-runtime/<session-id>`. The API
key exists only in the child process environment. Personal
`~/.pi/agent/models.json` and `settings.json` do not affect managed sessions.

### ChatGPT subscription from a remote browser

The deployed service resolves a bare `CARLO_PI_EXECUTABLE=pi` from the user's npm
global installation before looking at the service PATH. Explicit executable paths
remain authoritative. This prevents launchd from selecting a different Homebrew Pi
than the npm installation maintained by CARLO's weekly update job.

In **Settings → Models → ChatGPT subscription**, select **Collega ChatGPT**.
CARLO shows the authorization link and a temporary device code supplied by Pi.
Open the link on the computer or phone you are using, sign in with your existing
OpenAI account (including **Continue with Google**) and enter the code. No browser
or remote desktop is required on the CARLO server. OpenAI may require enabling
device-code login in ChatGPT's security settings first. CARLO polls for
completion. The pending login expires after 15 minutes and can be cancelled
in Settings.

This uses the installed Pi's `openai-codex` device-login support. Keep Pi updated
on the server. After connecting, assign the desired subscription models to roles
under **Coding agents**. The Pi catalog supplies model choices and limits.
The first request confirms whether the account can use the selected model.

Pi stores and renews OAuth credentials on the server under
`CARLO_ARTIFACT_ROOT/pi-subscriptions`, with owner-only directory/file permissions
(0700/0600). Unlike API keys encrypted in PostgreSQL, these are Pi-managed credential
files. Protect that state directory and its backups as credentials. The artifact
root must be outside every registered project repository. Credentials are not sent
to the browser, stored in task evidence or copied from personal Codex/Pi accounts.
Jobs use a shared store so Pi can serialize token refreshes. Each new
authorization gets its own store and connection identity. Running jobs keep
their original authorization.

Subscription usage consumes the account's plan allowance. Task details label it
**Included in subscription**, retaining token counts without assigning API token
prices. USD budgets apply to incremental API charges.
Quota/authentication failures remain errors in the selected profile: CARLO does
not switch automatically to an API key or another billing connection.
**Scollega ChatGPT** disables future assignments and asks Pi to clear every CARLO
subscription store, including earlier authorizations. It does not promise to cancel
requests already in flight or revoke the whole OpenAI account session remotely.
Manage remote access from ChatGPT settings when needed. A server restart
interrupts an unfinished login. Start it again from Settings.

See [OpenAI's headless login guide](https://learn.chatgpt.com/docs/auth#login-on-headless-devices).

### Interface language

The web interface supports English and Italian through
`frontend/src/locales/en.json` and `frontend/src/locales/it.json`. At first use it follows supported
browser languages and falls back to English. Choose a language or return to browser
detection in the Login screen or Settings. The explicit choice is saved locally in
that browser. Switching language preserves drafts and does not translate project
content, model replies, source, identifiers or raw technical diagnostics.
Numbers, dates, currency, plural forms and accessibility labels follow the selected
language. New UI copy belongs in locale files, with complete messages and named
placeholders. `npm --prefix frontend run check:locales` checks catalog parity,
placeholders, translation references and embedded JSX copy, and runs before builds.
CARLO's runtime, planning and UI-design skills carry this convention for future work.

### Global Pi packages

Under **Coding agents → Global Pi packages**, register explicit `npm:` or
`git:` sources. CARLO installs them through Pi into immutable artifacts below
`CARLO_ARTIFACT_ROOT/pi-packages`, refreshes unpinned sources weekly, retains
the previous version after a failed update, and sends one concise Telegram
summary. Global defaults are loaded by every profile and cannot be excluded
locally. Each profile may add enabled packages. Standalone CARLO skills remain
separately selectable. Each Task records package versions loaded and skills
actually used by its Pi session.

## Project delivery and planning

For a new app or website, or a substantial redesign, Discovery and feature
planning check the project's design documentation and existing UI. When the
visual direction is open, Carlo proposes two or three options with links to
screenshots or previews and asks which to use. It records the choice in the
Brief and the applicable work's visual acceptance criteria. For a durable
direction, implementation updates the project's `DESIGN.md` or equivalent.
`frontend-design` is selected by plans that implement a visual design and can
also be enabled for an individual agent in Settings. Interactive Pi under
`--as complete` uses the same [visual design policy](../prompts/visual-design.md).

Before proposing a feature for implementation, Discovery searches project
Markdown for delivery instructions in the README, relevant docs, project
instructions, or `DELIVERY.md`. No particular filename is required. CARLO applies
the shared local delivery defaults where the target and procedure are clear.
When a consequential choice remains, Discovery or direct feature planning asks
through the existing question channel and records the answer before approval.

Every new feature plan declares its delivery procedure, prerequisites, evidence,
outputs and runnable checks in `metadata.delivery`. Include its checks in final
validation. Approval and task creation from Discovery require the contract and
its final checks. Pi reads the project Markdown and CARLO validates the
delivery contract. Old unapproved plans need a complete replan.
See [CARLO's delivery procedure](../DELIVERY.md).

### Local integration and Download

New plans for runnable projects include a root Makefile with documented entry
points for help, build, test and first run, reusing existing equivalents. When
there is a locally usable package, the plan includes a packaging target, a
Download artifact and first-use instructions. Checkout-only plans explain how to
try the delivered work from source.

CARLO's shared agent policy requires a Makefile production-container build for
each backend service and a working Compose setup for the project's local stack.
Native clients keep their native toolchain. Planning includes missing support and
asks about unresolved runtime configuration before approval. List integration
checks in both `delivery.integration_commands` and `validation_commands` so
the last child must pass them before completion.
The committed `carlo-actions.yaml` exposes the project's start/check/stop commands
for manual execution against its local integration instance. Actions use detached,
disposable checkouts. Run lasting services from versioned images backed by stable
data volumes outside those checkouts.

Declare packaged downloads in the delivery contract:

```json
"artifacts": [
  {"path": "dist/App.zip", "label": "macOS application"},
  {"path": "dist/integration-report.zip", "label": "Integration report"}
]
```

After final validation, CARLO privately copies these explicit files beneath
`CARLO_ARTIFACT_ROOT/downloads`, records their checkpoint and SHA-256, and lists
them in the authenticated Download tab. Later builds cannot overwrite those
copies. A missing file blocks delivery with an explicit reason. Directories must
be packaged first. Use regular files with visible names. Legacy and checkout-only
plans use an empty artifact list.
A child that produces a downloadable package can declare its own `delivery` in
the approved feature plan. CARLO runs those build and verification commands on
the child's final technical slice and archives the verified files under the
child's task ID. The parent can still declare a package built during final
integration.

Downloads remain associated with their task history. Deleting that history removes
the catalog entry. No expiry or automatic archive deletion is configured.
Existing files can also be explicitly imported from the Download page by choosing
their project, task and project-relative path. These copies are labeled imported,
with no invented build commit or validation claim. Imports use the same path and
file protections and do not modify the source project.

`carlo-planning` combines adapted grilling, documented domain decisions, and spec
synthesis in one skill. Questions use CARLO's single-question channel. Planning
reads the project and emits a Brief, Plan, and task JSON.
Glossary/ADR changes are implementation work. No upstream skill installation,
issue publishing, or extra approval workflow is required. Attribution and MIT
terms are in [the planning skill notice](../skills/carlo-planning/NOTICE).

## Production deployment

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
the populated file. CARLO never changes an existing administrator implicitly.

Run the API and worker as two separately supervised processes:

```bash
set -a && source .env.production && set +a && make prod-api
set -a && source .env.production && set +a && make worker
```

Open the configured VPN URL. The API, SPA, and WebSocket share the same origin.
When HTTPS is added, change the origin to `https://...` and set
`CARLO_COOKIE_SECURE=true`.

The built frontend is a PWA. On iPhone/iPad choose **Share → Add to Home
Screen**. On supported desktop browsers, use the install action in the address
bar. Dynamic `/api` traffic, WebSockets, and Discovery chat are never served
from the service-worker cache. When a new frontend is available CARLO shows an
explicit **Update now** banner instead of refreshing during a conversation.

### User deployment

On macOS and Linux the complete production setup runs without root privileges
in the current user's session. macOS uses one Aqua `LaunchAgent`. Linux uses
one `systemd --user` service. `carlo-service.sh` supervises the API and worker
processes together:

For unattended macOS app/UI testing, complete the
[macOS permission setup](#macos-permissions-for-app-builds-and-ui-tests) and run
`make mac-check` before deploying.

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
diagnosis. Planning prompts are intentionally preserved in its runtime bundle.

On first deployment, `.env.production` is copied to
`~/.config/carlo/.env.production` with mode `600`. Later deployments preserve
that file. `make deploy` installs dependencies, builds the UI, migrates
PostgreSQL, bootstraps the admin, and starts both services. The PostgreSQL role
and database must already be accessible to the deployment user. If the
encryption key is missing or still a placeholder, deployment generates it once
in that protected file. Existing real keys are never changed.

The UI footer shows its version, build number, Git revision and build time.
Select the version to open the release history.
Record release changes in the [changelog](../CHANGELOG.md) when bumping the version.
`make deploy` reserves a new build number under `~/.local/var/carlo/builds`
even when the revision stays the same. Failed builds can leave gaps. An ordinary
local frontend build does not use this counter.

```bash
make undeploy
```

On macOS the services start at graphical login. On Linux they start with the
user's systemd session. Unattended boot before login additionally requires
systemd lingering, configured separately by the machine administrator.

Undeploying stops and removes only the service definitions. Application files,
configuration, PostgreSQL data, artifacts, and logs are preserved.

### Carlo Discovery in a terminal

Open **Download → Carlo → Discovery** to get the binary for macOS Apple
Silicon, Linux x86-64 or Windows x86-64. The page highlights a matching build
when it recognizes the browser's platform. The other binaries remain available.

On macOS or Linux, rename the binary to `carlo-discovery` and give it execute
permission with `chmod +x carlo-discovery`. On Windows run the downloaded
`.exe` from PowerShell or Command Prompt. Use Carlo's usual server URL:

```bash
./carlo-discovery --server https://carlo.example --project DIMMELA
./carlo-discovery --server https://carlo.example --resume 42
```

Sign in with the same account as the web UI. The session cookie stays in the
process's memory. `/list` lists saved Discoveries, `/list all` includes every
project, and `/open 42` opens the saved conversation with its history.
`/new DIMMELA` starts a new conversation. `/plan` lists proposals and
`/plan ID` shows their details. `/queue ID` shows the plan before asking for
confirmation. You can pass multiple proposal IDs to review and queue them
together. The server worker runs approved tasks even after the client exits.
Use `/stop` to interrupt a Discovery turn.

Build the three standalone binaries with `make discovery-cli`. The output is
under `dist/carlo-discovery/`. `make deploy` copies any built binaries into
the server installation for the authenticated Download page.

### Manual Pi over SSH

`make deploy` installs `~/.local/bin/carlo-pi-run` for the deployment user.
To open Pi over SSH, allocate a terminal:

```bash
ssh -t carlo@<carlo-host> '~/.local/bin/carlo-pi-run --as implementation --project DIMMELA'
```

Use `--as complete` to plan, edit, and run tests in one interactive session.
The profile loads `carlo-planning`, `carlo-runtime`, global defaults, and the skills
and packages selected under **Settings → Coding agents → complete**. It starts with
the Planning model and the Implementation tools. The model and reasoning are
configurable in Settings.

`--project` accepts a registered project key or a Git checkout root such as
`~/Projects/dimme.la`. Relative paths are resolved from the current directory.
The profile defaults to `implementation`. The command uses the selected profile's
model and credentials, reasoning, context settings, tools, skills, installed
packages and sandbox. Manual sessions use their own transcript directory and
apply the tool-call limit per prompt. Profiles with a per-job cost cap require
a CARLO job.

The terminal edits the checkout you choose. During a manual session in the
registered checkout, the worker waits before executing another implementation
job. Use a separate Git worktree for concurrent work. The terminal does not
create a CARLO task or run its validation and delivery pipeline.

### macOS permissions for app builds and UI tests

**Before the first unattended macOS UI test**, run this from the graphical
session of the user that runs CARLO:

```bash
make mac-check
```

This read-only check reports whether UI automation still needs a password,
identifies the Python runtime and lists the remaining manual privacy/signing
checks. It exits nonzero when the automation-authentication query fails or
reports that authentication is required. Run it again after completing setup.
The same report is printed by `make prod-check` and during `make deploy`, before
services start. A deploy warning does not block projects that do not need UI
tests. The check does not enable permissions or change the Mac automatically.

Set up native app builds in the graphical session of the same macOS user that
runs CARLO. That user can remain a standard user and use a signing certificate
from a separate Apple Account. RustDesk can show the graphical session while
UI tests run.

Before leaving a native app project unattended:

- In **System Settings → Privacy & Security → App Management**, authorize the
  runtime macOS identifies as modifying app bundles. For a Python-based CARLO
  service this may appear as **python3.14**. Inspect the actual installed runtime
  with `~/.local/lib/carlo/backend/.venv/bin/python -c 'import pathlib,sys; print(pathlib.Path(sys.executable).resolve())'`.
  This approval applies to all scripts run by that interpreter.
- The **“access data from other apps”** prompt concerns app-container data,
  separately from App Management and signing keys. Clicking **Allow** can grant
  access until that process quits. Another run may prompt even with
  an unchanged Python binary. For unattended access to app-container data, an
  administrator can explicitly authorize the responsible runtime under
  **System Settings → Privacy & Security → Full Disk Access**. Select the actual
  `Python.app` used by the service. With Homebrew it
  is typically below `/opt/homebrew/Cellar/python@3.14/<version>/Frameworks/Python.framework/Versions/3.14/Resources/Python.app`.
  Restart CARLO after changing the grant. This grants that interpreter
  system-wide access within the user's existing BSD permissions and ACLs.
  The operator must enable it explicitly. See Apple's explanation of
  [app-container consent and Full Disk Access](https://developer.apple.com/videos/play/wwdc2023/10053/?time=1170).
- Check unattended UI automation with `/usr/bin/automationmodetool` (no arguments:
  status only). If it says authentication is required, the **XCTest / Enable UI
  Automation** password request can recur. An administrator can explicitly opt
  this Mac into unattended UI automation, then verify the status:

  ```bash
  sudo /usr/bin/automationmodetool enable-automationmode-without-authentication
  /usr/bin/automationmodetool
  ```

  The status must say **DOES NOT REQUIRE user authentication**. Automation Mode
  itself may still be disabled between runs. This is a device-wide setting for
  enabling UI testing, intended for CI and standard-user test accounts. CARLO
  remains a standard-user service. It does not grant app-data/keychain access or
  replace Accessibility permission. Restore the authentication requirement with
  `sudo /usr/bin/automationmodetool disable-automationmode-without-authentication`.
  See Apple's installed `man automationmodetool` and the
  [XCTest authentication discussion](https://developer.apple.com/forums/thread/693850).
  An ordinary CARLO deployment does not change this preference automatically.
- For signed app tests, keep a stable **Apple Development** identity across app
  and test targets. The certificate and private key must be available in the
  deployment user's keychain. If `codesign` requests access to that key, select
  **Always Allow** for that request to permit later unattended signing.
  Interactive `make deploy` on macOS asks for an Apple Development team ID
  when the installed CARLO configuration has none. Press Enter to skip.
  For automated deployments, set `CARLO_XCODE_DEVELOPMENT_TEAM` in the installed
  CARLO `.env.production`. The service passes that team to direct `xcodebuild build`,
  `build-for-testing`, and `test` validations with `-destination 'platform=macOS'`
  or `-sdk macosx`. Explicit signing settings on the command line and custom
  `xcconfig` files take precedence. Existing unsigned plans that pass
  `CODE_SIGNING_ALLOWED=NO` need an updated validation command to use the team.
- Run the project's targeted UI smoke test and inspect its actual result before
  resuming unattended work. A completed build or an app visible on the remote
  desktop does not establish that its tests passed. Pending system dialogs can
  leave an app in the background or a test runner waiting without output.

App-data, app-management and signing-key approvals normally persist for the
authorized identity. Replacing the interpreter or changing the app's signing
identity may require new confirmation. A one-time XCTest password response is
not the same as configuring unattended Automation Mode.
See Apple's [Privacy & Security settings](https://support.apple.com/guide/mac-help/mchl211c911f/mac)
and [code-signing keychain diagnostics](https://developer.apple.com/forums/thread/712005).

### Telegram

Create a bot with BotFather, send that bot one message, and put its token and
your single destination chat ID in `.env.production`. `CARLO_TELEGRAM_LEVEL=all`
sends informational and blocking events. The `blocking` level omits routine
informational events. Placeholder values disable Telegram cleanly. Delivery uses Telegram's
official HTTPS `sendMessage` API, is deduplicated across restarts, and never
blocks task execution.

Approving a plan sends one summary with the number of tasks created. Automatic
child creation and approval remain in the event history without separate
Telegram messages. Execution and failure notifications still follow the level.
Execution failure and block notifications include the latest recorded cause
and retry limit when available.

Both levels send an hourly update for the task the implementation worker is
running. It includes the current attempt and step, the latest verified checkpoint,
checks completed since the previous update, and the time since the last event.
When a command is running, the update includes its duration and a recognized
command name. The update schedule survives a worker restart.
