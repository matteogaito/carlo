# Frontend code index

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

## Technical replan action

The child task Actions menu uses `technical_replan_allowed` from the approved revision, so a newer unapproved revision does not hide the action. The API action queues planning and archives unverified checkout changes before the new plan runs.

- Button: `src/App.tsx::TaskDetail`
- API call: `src/api.ts::replanTechnicalTask`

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

Task detail highlights all current failed checks after the plan, with command,
exit code, attempt, timestamp and recorded output. Stop-policy reasons appear
separately after the failed checks. Validation rows can load the last 64 KB of
their log on demand through the authenticated API, with loading/error/retry states.
Failure selection excludes evidence
before the latest execution/attempt, including when recent activity is truncated.
Specific Advisor/runtime/limit reasons are retained over generic failed outcomes.
Activity shows validation command exit codes and error/reason text.

- Failure summary and event details: `src/App.tsx::TaskDetail`
- Expandable validation evidence: `src/App.tsx::ValidationEvidence`, `src/api.ts::getValidationLog`

## Compact home navigation

Desktop navigation shares the masthead with the logo and runtime/account controls.
Creation buttons share one row with horizontally scrollable project filters; the
project form expands below it. Mobile keeps navigation at the bottom.

- Composition: `src/App.tsx::App`, `src/App.tsx::CreateStrip`
- Spacing and responsive layout: `src/styles.css::.masthead`, `.create-strip`, `.project-filter`
