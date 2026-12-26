# Frontend code index

## Worker readiness

`src/App.tsx` shows worker startup checks in Settings, dispatch blockers on the board
and persistent intervention notices linked to the relevant task. The snapshot
comes from `src/api.ts::workerStartup` and live `worker.blocked` and `worker.started`
events. Task details show `idle_timeouts` for the task and its children,
with a private link to each available desktop screenshot.

## Action pipelines

`src/ActionsView.tsx` lists committed workflows, release progress, previews and
promotion confirmations. `src/PipelineDialog.tsx` edits the inventory and project
bindings. `TaskDetail` and `DiscoveriesView` submit the optional test deployment
at approval. The API contract is in `src/api.ts` and translations use `ci.*`.

## Project downloads

A single Download tab lists archived deliveries across projects, with project and
task filters, cursor pagination, version/task links, size, date, instructions and
SHA-256. Links download authenticated immutable copies, not live working files.
Delivery events refresh the list; stale responses cannot overwrite newer filters.
An explicit import form archives existing files by project/task/path. Imported
files are visibly distinguished from validated deliveries and have no build SHA.

- View and list states: `src/DownloadsView.tsx::DownloadsView`
- API contract: `src/api.ts::DownloadArtifact`, `httpApi.listDownloads`
- Navigation and task link: `src/App.tsx::App`, `TaskDetail`
- Localized copy: `src/locales/en.json`, `src/locales/it.json` (`downloads.*`)


## User interface language

English and Italian copy lives in flat JSON catalogs with stable keys. Browser
language detection falls back to English; an explicit choice in Login/Settings is
saved in localStorage. Language changes rerender the current view without clearing
forms or changing API/domain identifiers; `html.lang`, numeric/date/currency output
and accessibility labels follow the selection. Rich placeholders render React nodes,
never translated HTML. Plurals use Intl.PluralRules. Technical diagnostics and
user/model content remain in their original language.

- Locale state, fallback, formatting and selector: `src/i18n.tsx`
- Language files: `src/locales/en.json`, `src/locales/it.json`
- Typed backend-error rendering: `src/api.ts::request`
- Build gate for catalog keys, placeholders and embedded JSX copy: `scripts/check-locales.mjs`
- Runtime/detection/persistence/safe-rendering checks: `src/i18n.test.tsx`

## ChatGPT subscription connection

Settings shows Pi's device code and official authorization link in the user's
browser, polls without overlapping requests, supports cancellation/disconnect,
and reloads the provider catalog after authorization. Profiles are never changed
automatically. Subscription usage is labeled as included in the plan instead of
being estimated from API token prices or counted as unknown cost.

- Connection controls: `src/SettingsView.tsx::ChatGPTConnection`
- Device-login API: `src/api.ts::SubscriptionLogin`, `httpApi.startChatGPTLogin`, `httpApi.getChatGPTLogin`
- Subscription cost display: `src/App.tsx::ModelCosts`
- Remote-browser and cancellation tests: `src/SettingsView.test.tsx`

## Provider balance in Settings

Each provider card shows a balance row loaded on mount and reloaded together
with the catalog when the card refresh button is pressed. The contract is
`ProviderBalance` from `GET /api/settings/model-providers/{id}/balance`: an
available result formats `remaining` as USD with the active locale's
`Intl.NumberFormat`, subscription shows the included-in-subscription label,
unsupported shows a generic unavailable message, and any error or rejected
request shows a generic message with a local retry that reloads only the
balance. Balance failures stay inside the card: they never set the global
settings error, never hide providers/catalog/controls, and never expose
`error_code`, tokens or technical details. Stale responses are ignored via a
request counter, and an available payload without a usable USD amount falls
back to the generic error. Tests run in jsdom with mocked `Api`; no live
OpenRouter calls and no browser screenshots.

- Balance contract and call: `src/api.ts::ProviderBalance`, `httpApi.getModelProviderBalance`
- Card row, local states and retry: `src/SettingsView.tsx::ProviderCard`, `BalanceValue`, `BalanceError`
- Localized strings: `src/locales/en.json`, `src/locales/it.json` (`settings.balance*`, `settings.retry`)
- State coverage tests: `src/SettingsView.test.tsx`

## Discovery scrolling, streaming and cancellation

Discovery fills the remaining viewport beneath navigation and banners. List,
transcript and context scroll independently; the composer stays in the chat's
last grid row. Incoming messages follow the bottom only while the user is there.
Only persisted Discovery changes refresh HTTP data; token/tool events update the
stream directly. Refreshes are serialized, stale selections are ignored, and a
failed refresh preserves the conversation/draft with an explicit retry. Running
turns show Stop in place of Send, including canonical planning. Missing plans do
not claim to be running when the turn is idle.

- Refresh/selection guards, composer and Stop: `src/DiscoveriesView.tsx::DiscoveriesView`
- Viewport and independent scroll: `src/styles.css::.shell.discovery-mode`, `.discoveries-page`, `.discovery-chat`, `.message-stream`
- Stable event subscription and reconnect refresh: `src/App.tsx::App`
- Live cursor, reconnect replay and connection errors: `src/api.ts::httpApi.events`, `request`
- Regression checks: `src/App.test.tsx`, `src/api.test.ts`

## Agent execution visibility

Task details place status and the current coding agent before the plan and its
feature tasks/technical slices. Activity follows the combined results and costs;
activity, agent changes and escalations show full local dates and times.

Task details show the selected agent and model from recorded invocations, with
recent changes and explicit child IDs on the parent. Model selection is available
only in agent settings. Configuration fingerprints distinguish settings changes
within the same profile; older records are labeled legacy. Runtime duration,
retries and completed/failed counts distinguish runtime completion from code
validation; checks passed/failed counts join recorded attempts by task and session.
Child selection and lifecycle events refresh the parent's detail.

- Agent evidence and history: `src/App.tsx::TaskAgent`
- Profile model configuration: `src/SettingsView.tsx`
- Advisor labels, including historical name: `src/agentProfiles.ts::profileLabel`
- Context and execution limits stay expanded: `src/SettingsView.tsx::AgentProfiles`
- API evidence shape: `src/api.ts::AgentExecution`

## Model cost visibility

Task details combine runtime outcomes, duration, retries, validation results,
token counts and USD costs in one card per exact profile/provider/model. Groups
with only usage or only outcomes remain visible; missing counters stay unrecorded.
Input totals include cache reads/writes; reused tokens are a subset of input.
Parent totals include child usage and refresh on child usage events, even when
later child activity shares the same refresh batch. Empty history is shown as
unrecorded rather than zero cost. Tracking applies to recorded task calls;
hardware, electricity and unattached Discovery chats are excluded.

- Cost display and estimate precision: `src/App.tsx::ModelCosts`
- Parent refresh: `src/App.tsx::App`
- API summary shape: `src/api.ts::Task.model_cost`
- Parent task contribution table: `src/App.tsx::ModelCosts`, `Task.model_cost.by_task` shows each child ID/title and parent-only work, with superseded/empty/subscription/partial-price states. The existing child-event refresh updates both the total and this breakdown.

## Project files and documentation

Project reads the selected project's working copy through a folder tree. Markdown links and Kor references open local source; Mermaid diagrams render in an isolated preview.

- Selection, navigation, symbol lookup and tree: `src/ProjectView.tsx::ProjectView`, `src/ProjectView.tsx::ProjectReader`
- Mermaid rendering and error handling: `src/MermaidDiagram.tsx::MermaidDiagram`
- Read-only file API: `src/api.ts::httpApi`

## Technical planning progress

The task detail view shows live technical planning events and the time since Pi last reported activity.

- Entry point: `src/App.tsx::TaskDetail`
- Event labels: `src/App.tsx::planningEventLabel`
- Elapsed time: `src/App.tsx::formatElapsed`

## Technical slices

The task plan keeps the active execution package in `implementation_tasks` and the ordered full set in `technical_packages`. The detail view lists the full set and marks the current slice.

- Plan rendering: `src/App.tsx::StructuredPlan`
- Metadata shape: `src/api.ts::Plan`

## Replan actions

Both replan actions open a confirmation dialog with optional instructions for the planner.

The child task Actions menu uses `technical_replan_allowed` from the approved revision, so a newer unapproved revision does not hide the action. The API action queues planning and archives unverified checkout changes before the new plan runs.

- Buttons and dialog: `src/App.tsx::TaskDetail`, `src/App.tsx::ReplanDialog`
- API calls: `src/api.ts::replanTask`, `src/api.ts::replanTechnicalTask`

## Agent context limits

The Coding agents section shows a compact model default or override context window. Opening it offers power-of-two caps that fit the selected model's reported window and output limit. The cap is saved through the existing agent profile API.

- Controls and display: `src/SettingsView.tsx::AgentProfiles`
- API shape: `src/api.ts::AgentProfileSettings`

## Profile execution budgets

Optional attempts, escalations, tool calls and USD cost caps belong to each
profile. Empty controls inherit existing limits. Cost caps require known rates
and stop later activity after recorded charges reach the cap.

- Form and serialization: `src/SettingsView.tsx::AgentProfiles`
- API policy fields: `src/api.ts::AgentProfileSettings.execution_policy`

## Actionable task failures

Task detail highlights all current failed checks below the task controls, with command,
exit code, attempt, timestamp and recorded output. Stop-policy reasons appear
separately after the failed checks. Validation rows can load the last 64 KB of
their log on demand through the authenticated API, with loading/error/retry states.
Failure selection excludes evidence
before the latest execution/attempt, including when recent activity is truncated.
Specific Advisor/runtime/limit reasons take precedence over generic outcomes.
Watchdog interruptions show the time, interruption count and interrupted command
from the same run when recorded. A blocked parent links to the affected child.
Activity shows validation command exit codes and error/reason text.

- Failure summary and event details: `src/App.tsx::TaskDetail`
- Expandable validation evidence: `src/App.tsx::ValidationEvidence`, `src/api.ts::getValidationLog`

Attempts keep model and tool totals distinct from per-response truncations and
show the verified commit when the attempt passed validation.

- Attempt evidence: `src/App.tsx::AttemptEvidence`

## Test reports

The task action bar links to a dedicated report tab. The authenticated page groups
validation runs by local date and opens the newest run by default. Each run
loads its test cases, failure details, screenshot gallery and validation log.

- Page and entry link: `src/App.tsx::TestReportPage`, `TaskDetail`
- Date groups and run reports: `src/App.tsx::TaskTestReports`, `TestRun`
- Report API: `src/api.ts::getValidationReport`

Frontend tests run through Vitest in jsdom. When `CARLO_TEST_REPORT_DIR` is
set, `vite.config.mjs` adds the built-in `junit` reporter and writes
`<dir>/vitest.xml`, readable by `carlo.test_reports.read_report`; without the
variable `npm test` behaves as before and writes no report file. No report is
ever written into the repository.

## Build footer

The footer identifies the UI loaded by the browser. The deploy script reserves a
local build number and passes the revision, build time and working-tree state
to Vite. The version opens a history of releases and builds from `../CHANGELOG.md`.

- Footer and history: `src/BuildFooter.tsx::BuildFooter`
- Counter and build metadata: `../scripts/versioned-build.sh`, called by `../scripts/deploy.sh`

## Compact home navigation

Desktop navigation shares the masthead with the logo and runtime/account controls.
On desktop, creation buttons share one row with horizontally scrollable project
filters. At 900px and below, the project picker includes project creation and
the bottom bar groups secondary destinations under More. The mobile board
defaults to collapsible stages and remembers the list or single-stage Kanban
choice in localStorage under `carlo.mobileBoard`. Desktop keeps six columns.

- Composition: `src/App.tsx::App`, `src/App.tsx::CreateStrip`
- Stage navigation, task cards and drag interactions: `src/Board.tsx::Board`
- Spacing and responsive layout: `src/styles.css::.masthead`, `.create-strip`, `.project-filter`
