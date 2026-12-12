# CARLO

**Self-hosted orchestration for coding agents.** CARLO turns a project goal into
an approved plan, runs the work through Pi, and records the tests, Git checkpoints,
and artifacts behind each result.

[Quick start](#quick-start) · [Operator guide](docs/operations.md) · [Changelog](CHANGELOG.md)

## From goal to delivery

```mermaid
flowchart TD
    Goal["Project goal"] --> Plan["Discovery and plan"]
    Plan --> Approval["Human approval"]
    Approval --> Work["Pi implements the next task"]
    Work --> Check{"Validation passes?"}
    Check -->|Yes| Save["Git checkpoint"]
    Save -->|More work| Work
    Save -->|Final checks passed| Done["Report and declared downloads"]
    Check -->|Failure| Advisor["Retry or Advisor review"]
    Advisor -->|Ready to retry| Work
    Advisor -->|Needs a decision| Approval
```

- **Plan with the repository in view.** Use read-only Discovery to clarify a
  goal, agree on acceptance criteria, and preview the proposed tasks.
- **Stay in control.** Approve plans and changes to final validation. CARLO
  runs implementation tasks in order and resumes from recorded checkpoints.
- **Inspect the evidence.** The task view shows the active agent, model usage,
  validation logs, and retry history. The Test Suite shows unit, integration,
  and UI test results with named screenshots when available.
- **Try the result.** Run project Actions for local integration and retrieve
  packaged artifacts from Downloads. Browse the project checkout and its
  Markdown diagrams from the Project tab.

## How it fits together

```mermaid
flowchart LR
    UI["Web app"] --> API["FastAPI"]
    API <--> DB[("PostgreSQL")]
    Worker["CARLO worker"] <--> DB
    Worker --> Pi["Pi and the selected agent profile"]
    Pi --> Model["Configured model provider"]
    Pi --> Repo["Project checkout"]
    Worker --> Checks["Validation and artifact collection"]
```

PostgreSQL stores tasks and event history. Git stores source and checkpoints.
You choose the model, tools, and limits for each role, including Planner,
Implementation, Advisor, and Expert. CARLO records the effective profile for
each Pi session.

## Quick start

Requires Git, PostgreSQL, Python 3.12+ with `uv`, the Pi CLI, and Node.js with
npm (20.19+ on the 20.x line or 22.12+).

```sh
createdb carlov3
createdb carlo_test
cp .env.example .env
```

In `.env`, set a bootstrap admin password and replace
`CARLO_CREDENTIAL_ENCRYPTION_KEY` with the output of `openssl rand -base64 32`.
Keep `carlo_test` dedicated to tests.

```sh
set -a && source .env && set +a
make install
make migrate
make bootstrap-admin
```

Start `make api`, `make worker`, and `make ui` in separate terminals. Load `.env`
in the API and worker terminals. Open [localhost:5173](http://localhost:5173),
add a model provider in **Settings → Models**, assign profiles in **Coding agents**,
and register a Git project with a committed `carlo-Dev` branch.

Use `make test` to verify the checkout and `make build` to build the frontend.
For deployment with `make deploy`, follow the operator guide.

## Documentation

- [Configuration and deployment](docs/operations.md), including model access, Telegram, and macOS UI testing
- [Role-based architecture](docs/architecture/provider-agnostic-role-orchestration.md)
- [Delivery procedure](DELIVERY.md)
- [Backend code index](backend/CODE_INDEX.md) and [frontend code index](frontend/CODE_INDEX.md)
- [Changelog](CHANGELOG.md)
