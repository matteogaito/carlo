# Provider-agnostic role-based orchestration

User architectural directive and implemented job-boundary policy, 2026-11-15.
CARLO owns assignment and configuration; Pi executes the assigned profile.

## Architectural contract

Roles define responsibilities. Providers supply models. Users decide which
model performs each role. Pi executes the selected execution profile regardless
of where the model is hosted.

CARLO owns a catalog of execution profiles. It assigns each job to a catalog
profile, resolves that profile's effective configuration, and instructs Pi to
execute it. For example, a diagnosis job is assigned to the configured advisor
profile; a subsequent implementation job can be assigned to the configured
expert profile. CARLO owns both assignments. The diagnostic catalog profile is
`advisor` (renamed from `escalation` while preserving its ID and configuration).
No additional workflow stage is introduced.

Provider/model selection is a property of the selected CARLO profile. Pi must
receive the configuration selected by CARLO, including effort, tools, skills,
permissions and limits. It must not inherit a previous job's provider/model or
choose an execution profile independently. A profile switch selects the whole
destination profile. Task-level model overrides must remain absent.

- A role identifies workflow responsibility, such as planning, implementation,
  diagnosis or review. Existing role identifiers remain usable.
- An execution profile associates a role with a provider, model, effort, tools,
  permissions, skills, packages, context policy and execution limits.
- The runtime is Pi. Provider location does not create a different agent type.
- Every compatible available provider/model pair must be selectable for every
  role. Multiple roles may use the same model. Selecting a role and selecting
  its model remain independent operations.
- Changing the model assigned to a role does not change task definitions or
  workflow logic. Tasks do not acquire individual model overrides.
- The orchestrator routes by role and explicit user policies. It must not use
  provider identity or endpoint location to infer quality, price, performance,
  suitability or escalation destination.
- Protocol-specific compatibility belongs in provider/runtime configuration;
  it must not become provider-specific workflow routing.

## Advisor plan corrections and expert escalation

The Advisor evaluates the current checkout, validation evidence and recorded
Worker progress. CARLO does not infer missing source changes or classify model
quality from providers.

- `revise`: needed work was missing or the technical approach needs correction.
  The Advisor supplies a complete corrected package; CARLO validates it,
  records divergences and assigns the revision to Worker. This also resets any
  previous expert assignment for the replaced plan.
- `replan`: the approved child needs a new technical plan. CARLO invokes its
  technical planner and returns the resulting plan to Worker.
- `escalate`: the Advisor explicitly diagnoses an unsuccessful Worker loop on
  already-planned work. CARLO assigns the existing plan to the configured expert
  profile and records the diagnosis and attempt boundary. Missing/inactive
  expert configuration blocks explicitly. A revised package cannot be hidden
  inside an expert handoff.
- `blocked`: a product decision, credential or external dependency is missing.

Reaching the Worker attempt limit triggers an Advisor review; it does not select
an expert automatically. Plan gaps, scope warnings and different attempts with
recorded progress do not by themselves establish a Worker loop. Classification
belongs to the Advisor, not to CARLO source parsers or hash equality alone.

Malformed revisions are returned to the Advisor with concrete contract errors,
including conflicting file paths. Corrections use fresh jobs of the same profile
within its configured `max_attempts`; provider failures, cancellation and cost
budget failures are not retried as JSON-format errors. Exhausted corrections
remain an explicit failure, visible in task detail. No rejected revision is
applied and CARLO does not guess the intended edits. An explicit Retry after a
failed Advisor review resumes that review on the unchanged approved plan before
running Worker again; it does not spend another Worker cycle on the rejected
contract. A newly generated plan starts its normal execution instead.

## Configuration history and resumption

CARLO must record the catalog profile assigned to each job and the effective
configuration it passed to Pi. This execution record links workflow role,
profile identity and configuration history. Preserve provider and model identity, effective
effort, tools, permissions, skills/package revisions, context settings, limits,
runtime identity and applicable policies. Preserve credentials through secure
references; do not copy plaintext API keys into audit events or public views.

Running and resumable work must not silently adopt settings edits. Settings
edits, resumptions, retries and explicit changes of execution configuration must
have documented deterministic semantics and an auditable snapshot identity.

The boundary is the CARLO-assigned job/Pi session, not the entire parent or
its children:

- A new assignment resolves the selected catalog profile at that moment.
  Implementation retries are new jobs with new session IDs; they record the
  profile and configuration they actually receive. Expert handoffs select the
  whole destination profile. No previous model is carried across assignments.
- An in-flight CLI invocation and its bounded internal continuation keep the
  same configuration. Settings edits do not rewrite it.
- Reopening the same Pi session requires the same full effective configuration,
  runtime/model metadata, package versions and sandbox access. A mismatch or
  incomplete legacy manifest is rejected before starting Pi. It requires a new
  job/session; there is no silent fallback to Pi's personal settings.
- Discovery preserves its session while its assigned profile is unchanged.
  A profile change makes CARLO explicitly assign a fresh session and record
  `discovery.profile_assigned`, including old/new session and configuration IDs.
  Persisted conversation memory remains available. A budget-aborted process is
  discarded to keep its queued events out of later assignments.
- Audit records exclude credentials; credentials remain provider-managed.
  Normal API-key rotation refreshes the child environment without rewriting a
  full snapshot. Public URL/header metadata is sanitized.
- Historical jobs without full evidence remain identifiable as legacy. Their
  missing configuration is never reconstructed from current Settings.

## Efficiency and cost

Track tokens, monetary estimates and their provenance, elapsed duration,
retries and outcomes per role and model. Optimize successful completion and
overall efficiency; provider location is not an optimization policy.

Provider-reported charges, catalog estimates, user-configured operating-cost
estimates and unknown costs must remain distinguishable. A missing price must
not be inferred as zero because the endpoint is local. A zero API charge does
not establish zero hardware or electricity cost. Historical estimates must keep
their recorded provenance and must not be relabeled as provider invoices.

Users must be able to configure budgets and escalation policies independently
of provider type. This directive supplies no monetary thresholds, automatic
model rankings or default escalation changes; these remain explicit design
decisions rather than inferred defaults.

## Implementation controls

- `backend/carlo/model_providers.py::resolve_agent_profile` resolves the entire
  selected catalog profile. Provider identity does not force effort or reasoning.
- `backend/carlo/agent_activity.py` records the sanitized effective configuration,
  deterministic identity, runtime outcomes and duration. Task detail joins
  implementation verification outcomes to the actual session/model evidence.
- `backend/carlo/pi_runtime.py::PiRuntimeSnapshotBuilder.materialize` writes full
  session manifests and rejects changed or incomplete existing assignments.
- `backend/carlo/provider.py` applies CARLO's explicit model, effort, skills,
  tools, resource configuration and per-job cost/tool caps to CLI and RPC.
- `backend/carlo/discovery_runtime.py` owns Discovery job/session assignments and
  records lifecycle evidence, including interruption and budget failure.
- `backend/carlo/execution_policy.py` validates optional per-profile
  `max_attempts`, `max_escalations`, `max_tool_calls`, and `max_cost_usd`.
  Empty fields inherit the existing limits; no monetary cap is introduced by
  default. Implementation attempt limits count the current revision/cycle and
  assigned coding profile; planner limits bound format retries. Escalation
  limits apply where the workflow has an escalation path. With no explicit
  per-profile attempt count, the existing pipeline attempt ceiling remains a
  cumulative safety cap; configuring `max_attempts` selects a profile-cycle
  budget that starts at its recorded plan revision or expert handoff.
- `backend/carlo/orchestrator.py` applies those limits without provider-based
  routing. A reached monetary cap blocks implementation rather than triggering
  the same job again as an infrastructure interruption.
- `backend/carlo/model_usage.py` prefers explicitly provider-reported valid
  charges, otherwise estimates from known rates. Missing local prices stay
  unknown. Previously captured estimates remain historical estimates.
- Settings exposes the same provider/model catalog for each role and optional
  execution limits. Task views show configuration identities, changes, token and
  monetary coverage, runtime outcomes, retries, duration and verification counts.

A monetary cap is per job and requires known estimated rates before execution.
It stops further activity after recorded cost reaches the cap. A response may
cross the cap before accounting arrives; incurred charges cannot be undone.
Unreported/incomplete response usage remains unknown. Hardware and electricity
are outside API-charge tracking and are never inferred to be free.

Workflow responsibilities are unchanged; the diagnostic profile is named Advisor.
No automatic ranking, additional
model-selection system or task model override has been introduced.
