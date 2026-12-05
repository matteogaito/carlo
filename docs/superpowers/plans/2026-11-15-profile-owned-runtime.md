# Profile-owned runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** CARLO assigns every job to a catalog profile and Pi executes its complete, auditable configuration independently of model provider or location.

**Architecture:** Reuse catalog profiles and the existing Pi snapshot builder. Record a secret-free effective profile and fingerprint for each job; an existing session cannot silently change configuration. New CARLO job assignments resolve the current catalog profile. Execution budgets belong to profiles and retain existing behavior when unset.

**Tech Stack:** Python, SQLAlchemy/PostgreSQL, Pi CLI/RPC, React/TypeScript; no new dependencies.

**Spec:** `docs/architecture/provider-agnostic-role-orchestration.md`

## Global Constraints

- CARLO owns job-to-profile assignment; Pi is the runtime, never the routing authority.
- No task model overrides, provider rankings or hosting-based agent classes.
- No plaintext credentials in snapshots, events or API views.
- No production database writes, deployment, restart, paid model calls or task resumption.
- Preserve user changes and existing profiles; no role renaming or extra workflow stages.
- Same assigned job/session keeps its effective profile; new assignments resolve current settings. Configuration mismatch on an existing Pi session is explicit and cannot fall back to Pi defaults.
- Existing sessions without full evidence are labeled legacy; do not invent historical configuration.
- Optional profile execution limits inherit existing limits when absent; do not introduce monetary thresholds.

## Review Focus

- Identical provider/model under different profile names must preserve distinct tools/effort/skills.
- Editing a profile while work is running must not rewrite the current job's snapshot.
- Legacy manifests, interrupted sessions and Discovery cached processes must not silently inherit another configuration.
- A missing price must remain unknown, while an explicitly provider-reported zero remains known.
- Invalid or exceeded budgets must prevent further execution and retain incurred usage and lifecycle evidence.

### Task 1: Provider-independent profile resolution and cost provenance

**Files:** `backend/carlo/model_providers.py`, `backend/carlo/model_usage.py`, corresponding tests.

- [x] Add regressions for identical configured profiles across provider names and locations, requested effort, missing local prices, and Pi provider-reported cost.
- [x] Run focused tests to observe failures.
- [x] Remove provider-name effort/reasoning overrides; keep protocol compatibility separate. Capture configured profile permissions, context policy and execution policy in the runtime DTO.
- [x] Use valid provider-reported charges when explicitly identified; otherwise calculate catalog estimates. Unknown local rates remain unknown. Preserve legacy recorded zero API estimates without claiming operating costs.
- [x] Run focused tests; retain cost recovery behavior.

### Task 2: Configurable profile execution policies

**Files:** `backend/carlo/execution_policy.py`, `backend/carlo/models.py`, `backend/carlo/api.py`, new Alembic migration, `frontend/src/SettingsView.tsx`, `frontend/src/api.ts`, API/UI/migration tests.

- [x] Add validation tests for optional `max_attempts`, `max_escalations`, `max_tool_calls`, and `max_cost_usd`; reject nonpositive/incompatible values and unknown keys.
- [x] Add profile `execution_policy` JSON with default `{}` and expose it in profile settings. Empty fields inherit current limits; no new monetary default.
- [x] Add profile forms and explain that limits apply independently of provider. A cost cap requires known estimated rates and stops further activity after recorded cost reaches the cap; it cannot undo charges already incurred.
- [x] Verify API, UI and schema migration against test-only storage.

### Task 3: Exact effective configuration and immutable job evidence

**Files:** `backend/carlo/agent_activity.py`, `backend/carlo/provider.py`, `backend/carlo/pi_runtime.py`, tests.

**Interfaces:** `agent_selection(profile, session_id)` retains existing fields and adds `configuration`, `configuration_id`. `AgentProfile` gains optional `permissions`, `context_policy`, `execution_policy` dictionaries. Same job configuration mismatch raises an explicit provider error.

- [x] Test secret-free complete configuration, deterministic fingerprint, profile isolation, full profile passed to Pi, same-session configuration mismatch and legacy manifest handling.
- [x] Extend manifests and launch evidence with effective configuration, actual resources, runtime identity and limits. Do not rewrite an existing complete configuration.
- [x] Emit `agent.completed`/`agent.failed` lifecycle evidence with duration and usage identity; preserve raw Pi output and incurred usage on failure.
- [x] Enforce configured job tool/cost caps using usage events before allowing more execution. Never silently invoke a managed profile without a runtime snapshot.
- [x] Verify CLI and RPC behavior with fake executables.

### Task 4: CARLO assignments, resumption and role metrics

**Files:** `backend/carlo/orchestrator.py`, `backend/carlo/discovery_runtime.py`, `backend/carlo/api.py`, corresponding tests, task UI.

- [x] Test current profile settings on new jobs, unchanged config on continuations, explicit configuration-change evidence on a later assignment, whole-profile expert switching and accurate attempt session IDs.
- [x] Honor profile attempt/escalation/tool limits in existing orchestration paths. Keep routing decisions provider independent.
- [x] Give changed Discovery profiles new CARLO-assigned session IDs, retaining transcript memory and old evidence. Persist lifecycle evidence for task callbacks and Discovery proposal attribution.
- [x] Summarize duration, retries and outcomes per profile/model alongside token/cost data without treating model text alone as validated success.
- [x] Show profile configuration identity and changes in task detail; parent attribution stays explicit.

### Task 5: Integration and documentation

- [x] Update architecture, CODE_INDEX and README with actual job-boundary policy, legacy behavior, cost provenance and configurable limits.
- [x] Run backend suites sequentially, frontend tests/build, extension tests, compile and diff checks. Inspect migration against temporary test tables.
- [x] Read the connected code for a final review and address material findings before claiming completion.

## Execution notes

The user explicitly authorized implementation in the existing shared workspace.
Independent provider/cost and settings domains can run in parallel with distinct
file ownership; PostgreSQL test suites remain serialized.


Final review corrections: RPC cancellation preserves idle timeouts and records
failure evidence; capped/failed Discovery processes are discarded; provider
error responses cannot count as completed jobs. Resumed expert attempt capacity
counts that profile rather than previous implementation attempts. All Pi coding
paths report retry identity. These paths have focused regression coverage.

No production restart, deploy, model call or task mutation was performed.

Verification: full backend suite 508 passed; frontend 52 passed; all 12 extension
tests passed; TypeScript/Vite build, Python compile and diff checks passed.
Migration upgrade/downgrade is covered with temporary test tables. No production
migration was applied. A final focused provider/resolver/Discovery run covers
the strict managed-runtime fallback guard and fresh proposal profile lookup.
