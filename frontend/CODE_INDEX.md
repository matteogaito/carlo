# Frontend code index

## Agent execution visibility

Task details show the selected agent and model from recorded invocations, with
recent changes and explicit child IDs on the parent. Model selection is available
only in agent settings. Child selection events refresh the parent's detail.

- Agent evidence and history: `src/App.tsx::TaskAgent`
- Profile model configuration: `src/SettingsView.tsx`
- API evidence shape: `src/api.ts::AgentExecution`

## Model cost visibility

Task details show estimated USD API costs, model/role breakdown, token counts and unpriced-call coverage. Parent totals include child usage and refresh on child usage events, even when later child activity shares the same refresh batch. Empty history is shown as unrecorded rather than zero cost. Tracking applies to new recorded task calls; hardware, electricity and unattached Discovery chats are excluded.

- Cost display and estimate precision: `src/App.tsx::ModelCosts`
- Parent refresh: `src/App.tsx::App`
- API summary shape: `src/api.ts::Task.model_cost`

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
