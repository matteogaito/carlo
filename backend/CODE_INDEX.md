# Backend code index

## Validation watchdog and live logs

Each validation command has a 30-minute wall-clock limit, independent of Pi's idle watchdog. Output goes directly to the artifact while a RUNNING validation row makes it available through diagnostics. Timeout terminates the isolated process group (TERM, five-second grace, then KILL), persists TIMED_OUT/124 and feeds the normal retry path. Stop cancels the runner once and performs the same cleanup, recording CANCELLED. Start/completion events retain command, attempt, artifact and final outcome.

Validation commands run through Bash with `pipefail`, so `&&`, pipes and redirection keep their declared meaning without hiding failed pipeline stages. Requested Xcode suites are still checked in command chains. A timed-out command is not spawned again on the unchanged checkout: simple commands use canonical argv while shell programs preserve their quoting and expansion syntax; native Git tree fingerprints include the tree left by the command. Identical repeats return REPEAT_PREVENTED/125 to Pi for correction. Legacy timeout commands are normalized again; missing old tree data is explicitly reported while conservatively adopting the current tree. Each execution preserves its own log, including recovery within the same attempt.

- Deadline, process lifecycle and validation: `carlo/orchestrator.py::VALIDATION_TIMEOUT_SECONDS`, `_terminate_validation`, `ImplementationPipeline._validate`
- Input identity: `carlo/orchestrator.py::_validation_command_key`, `carlo/git.py::GitWorkspace.tree_hash`
- Stop propagation: `carlo/worker.py::_run_implementation_with_stop`
- Live artifact diagnostics: `carlo/api.py::diagnostic_task_logs`

## Per-task model cost estimates

Only new final assistant responses are recorded. Pi receives prices from its installed OpenAI/OpenRouter chat-model catalog, including cache rates and long-context tiers; local OMLX has zero provider API charge. Missing catalogs or prices remain unknown rather than appearing free. Applied rates and their source are captured with provider, model, profile, response identity and token counts; CARLO calculates the USD estimate from those counters, including cache TTL and context tiers. Streaming updates and session summaries are not charged again. Failed and truncated attempts retain their already recorded usage.

Task planning, technical planning, implementation and escalation persist `model.usage` events. Discovery proposal planning is attributed when its task is created; task-linked rework chats are charged to that task. Task detail sums these events; a parent includes itself and every child, including superseded children. Response identities prevent duplicate totals. Unpriced calls stay visible alongside the known subtotal. Unattached Discovery conversations, provider invoice adjustments, hardware and electricity are not included. Recorded calls with complete counters but missing prices can be estimated on read from the current installed catalog. These recovered estimates are marked and never modify the original events; calls before usage recording began cannot be reconstructed.

- Pricing lookup and cost ledger: `carlo/model_usage.py`
- Managed Pi prices and final-response stream: `carlo/pi_runtime.py::PiRuntimeSnapshotBuilder.materialize`, `carlo/provider.py::PiProvider.run`
- Task callbacks: `carlo/api.py::continue_planning`, `carlo/orchestrator.py::ImplementationPipeline._prepare_technical_plan`, `ImplementationPipeline._pi_step_handler`
- Parent totals: `carlo/api.py::_task_view`

## Agent selection and execution evidence

Model selection belongs to coding-agent profiles. Tasks have no model override. Each invocation resolves its profile again; escalation selects the complete coder-expert profile and records a durable handoff. A technical slice, replan or manual retry starts from implementation again. Actual launches record `agent.selected` with the selected profile, provider, model and session; task detail exposes the latest launch and recent history independently of usage and billing.

- Fresh profile resolution: `carlo/model_providers.py::resolve_agent_profile`
- Coding role and handoff: `carlo/orchestrator.py::ImplementationPipeline._coding_profile_id`
- Launch evidence: `carlo/agent_activity.py`, `carlo/provider.py::PiProvider.run`
- Task detail: `carlo/api.py::_task_view`
- Legacy override removal: `alembic/versions/f7a8b9c0d1e2_agent_profile_routing.py`

## Plan approval notifications

Plan approval records the number of newly created tasks, including parent revisions approved through rework. Automatic child creation and approval stay in the event history but are skipped by Telegram, which sends one parent summary. Legacy queued approvals are recognized through the child's origin and initial revision. Execution and failure notifications keep their configured filtering and durable delivery.

- Approval and child events: `carlo/api.py::approve_plan_revision`, `carlo/api.py::_materialize_plan_subtasks`
- Summary and filtering: `carlo/telegram.py::format_event`, `TelegramNotifier.deliver_next`

## Project file browsing

The authenticated Project API reads the local working copy, including uncommitted files. Git ignore rules, hidden-path exclusions and symlink rejection apply both to discovery and reads; previews are bounded UTF-8 text.

- Inventory and exclusion policy: `carlo/project_files.py::list_files`
- Bounded reads and directory traversal protection: `carlo/project_files.py::read_file`
- Routes: `carlo/api.py::project_files`, `carlo/api.py::project_file`

## Execution pause and resume

Stopping an execution pauses its aggregate parent and active child. The worker checks task status before saving a technical plan, starting an attempt, or advancing a slice.

- API actions: `carlo/api.py::stop_task`, `carlo/api.py::resume_task`
- Active Pi cancellation: `carlo/worker.py::_run_implementation_with_stop`, `carlo/provider.py::PiProvider.stop_tasks`
- Worker guard: `carlo/orchestrator.py::ImplementationPipeline._require_running`
- Queue eligibility: `carlo/orchestrator.py::Orchestrator._eligible`

## Technical planning activity

The implementation worker records Pi activity while preparing a child's technical plan. These events let the task view show progress before local execution begins.

- Entry point: `carlo/orchestrator.py::ImplementationPipeline._prepare_technical_plan`
- Profile: `technical-plan`, seeded by Alembic with the feature planner's model and independent low reasoning
- Event mapping: `carlo/api.py::_planning_activity`
- Plan invocation: `carlo/planning.py::Planner.plan`

## Technical replan and slice checkpoints

The child task action stops the current attempt, queues a new technical plan from its approved feature, and restores the parent checkout to the last verified slice. Unverified edits are kept as a patch. A pending unapproved revision is superseded by the new plan. Each passing slice is committed before the next slice starts; file scope covers every slice of the child task.

- Action and event: `carlo/api.py::replan_technical_task`
- Restore and planner handoff: `carlo/orchestrator.py::ImplementationPipeline._restore_for_technical_replan`, `ImplementationPipeline._prepare_technical_plan`
- Patch archive: `carlo/git.py::GitWorkspace.archive_and_restore`
- Slice commit and scope: `carlo/orchestrator.py::ImplementationPipeline.run`

## Committed implementation progress

Subtask progress, retry fingerprints and file-scope warnings compare both committed and pending edits with the latest verified checkpoint. If no slice has passed yet, the previous child's checkpoint or the recorded parent start commit is used. Partial checkpoints do not hide unverified work; a clean index still proceeds to validation when the agent has committed changes.

Validation also runs when a provider produces no new diff: existing code may already satisfy the task, especially when an unfinished task adopts its start baseline after an upgrade. Failed checks still drive retries and escalation.

- Comparison baseline: `carlo/orchestrator.py::ImplementationPipeline.run`
- Combined committed/pending diff and paths: `carlo/git.py::GitWorkspace.diff_hash`, `carlo/git.py::GitWorkspace.changed_paths`

## Parent starting point and scope warnings

At parent execution start, before the first technical plan, a start commit preserves the current tracked edits and non-ignored new files on its branch. The durable `git.task_started` event records this SHA separately from verified checkpoints; retries reuse it. Fresh rework records a new start. The existing execution lock serializes snapshots with implementation; queued feature plans do not prepare branches early.

Changes outside suggested files and declared deviations continue through validation. Schema-valid technical revisions are applied automatically, with before/after fields retained as warnings in the same transaction. Child warnings are also attached to the parent; task detail retrieves their complete history independently of the recent activity limit. Schema and project-boundary checks remain enforced.

- Start commit: `carlo/git.py::GitWorkspace.start`, `carlo/task_start.py::ensure_parent_start`
- Execution handoff: `carlo/orchestrator.py::ImplementationPipeline.run`
- Revision validation/audit: `carlo/work_package_escalation.py::work_package_changes`, `ImplementationPipeline._escalate_work_package`
- Durable parent warning: `ImplementationPipeline._record_scope_warning`
- Detail fields and display: `carlo/api.py::_task_view`, `frontend/src/App.tsx::TaskDetail`

## Planner retries and inherited feature contract

Each planner call uses a fresh Pi session, including format retries. Technical slices retain the approved feature constraints; the final slice also carries its interfaces and acceptance criteria.

- Session isolation and format retries: `carlo/planning.py::Planner.plan`
- Feature contract: `carlo/orchestrator.py::ImplementationPipeline._prepare_technical_plan`

## Model thinking policy

Explicit profile effort enables reasoning in Pi for remote models even when a generic model catalog omits that capability. The omlx provider runs with thinking off.

- Catalog parsing: `carlo/model_providers.py::parse_openai_models`
- Effective profile: `carlo/model_providers.py::resolve_agent_profile`
- Pi model configuration: `carlo/pi_runtime.py::PiRuntimeSnapshotBuilder.materialize`

## Agent context limits

The model catalog or a model override supplies the context window; models without either cannot be selected. Each profile may set a power-of-two cap of at least 16k; runtime reserve and recent-context settings determine the usable input and the implementation context pack budget.

- Runtime policy: `carlo/model_providers.py::resolve_runtime_policy`
- Context pack allowance: `carlo/model_providers.py::context_pack_budget`
- Planner target: `carlo/model_providers.py::implementation_planning_target`
- Execution: `carlo/orchestrator.py::ImplementationPipeline.run`
- Settings API: `carlo/api.py::_profile_view`, `carlo/api.py::update_agent_profile`

## Truncated model output

A final assistant response with `stopReason: length` is incomplete, even when Pi exits successfully or the message has no text. The provider resumes the same persisted Pi session once, preserving prior tool results, working files and the remaining tool budget. This shares the existing single continuation allowance with context compaction. A second limit raises an explicit provider error before validation or slice advancement. The continuation is streamed as `output_limit_retry` activity.

- Detection and bounded continuation: `carlo/provider.py::_final_output`, `PiProvider.run`
- Execution activity: `carlo/orchestrator.py::ImplementationPipeline._pi_step_handler`
- Regression coverage: `tests/test_provider.py::test_output_limit_continues_saved_work_before_returning_success`, `test_repeated_output_limit_raises_instead_of_returning_partial_success`

## Pi-owned source inspection

Pi reads and interprets source with its tools. CARLO passes the approved Brief, work contract, permitted files and optional location hints, while checking metadata size and path boundaries. No source content, language parsing or symbol extraction is performed when building implementation instructions.

- Instruction handoff and path checks: `carlo/context_pack.py::build_context_pack`
- Planning and implementation invocation: `carlo/orchestrator.py::ImplementationPipeline._prepare_technical_plan`, `ImplementationPipeline.run`
- Agent responsibilities: `skills/carlo-planning/SKILL.md`, `skills/carlo-runtime/SKILL.md`

## Planner skill isolation

Pi sessions disable global skill discovery while keeping Carlo's explicit profile skills and packages. The plan profile keeps Carlo's planning skill and excludes the Superpowers package, whose approval flow conflicts with Carlo's JSON planning contract. Other profiles keep their configured packages.

- Pi launch flags: `carlo/provider.py::PiProvider.run`, `PiProvider.open_conversation`
- Package resolution: `carlo/model_providers.py::resolve_agent_profile`
