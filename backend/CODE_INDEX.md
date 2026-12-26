# Backend code index

## ChatGPT subscription and remote device login

Admin Settings start Pi's Codex device-code login and poll public progress only.
Pi owns token exchange and renewal; server credential stores live outside project
repositories with 0700 directories/0600 files. Jobs share the selected store through
a symlink so Pi serializes rotating-token refreshes. Each new authorization has a
distinct connection ID/store, preserving running sessions and snapshot auditability.
Subscription models use the same role catalog; no API-key or provider fallback is
configured. Usage retains token counts and an explicit subscription source, never
API catalog estimates. Pending logins are owner-bound, cancellable and time-limited;
server shutdown cancels them. Disconnect disables the provider and clears Pi stores.

- Device login lifecycle and catalog persistence: `carlo/subscription_auth.py::SubscriptionAuth`
- Pi OAuth adapter (public output only): `../scripts/pi-subscription-auth.mjs`
- Admin connection routes: `carlo/api.py::start_chatgpt_login`, `chatgpt_login_status`, `cancel_chatgpt_login`, `disconnect_chatgpt`
- Provider adapter and exact role resolution: `carlo/model_providers.py::fetch_openai_models`, `resolve_agent_profile`
- Shared credential store and sandbox exclusions: `carlo/pi_runtime.py::PiRuntimeSnapshotBuilder.materialize`
- Subscription usage and totals: `carlo/model_usage.py::model_usage_event`, `recover_model_usage`, `summarize_model_usage`
- Regression checks including offline installed-Pi integration: `tests/test_subscription_auth.py`
- Runtime selection at service startup: `../scripts/carlo-service.sh` resolves a bare `pi` from the user's configured npm global prefix, retaining explicit `CARLO_PI_EXECUTABLE` paths. Login/catalog helpers share the existing `pi-runtime.lock` with executions so the weekly npm updater cannot replace Pi mid-login.

## Localized UI error contract

Subscription operations return stable error keys and safe parameters; the browser
owns their display language. Pending login failures carry message keys, never token
responses. Other technical evidence and user/model content retain their source text.

- Structured connector errors: `carlo/subscription_auth.py::SubscriptionAuthError.detail`
- HTTP propagation: `carlo/api.py::start_chatgpt_login`, `chatgpt_login_status`, `cancel_chatgpt_login`, `disconnect_chatgpt`

## Live connections and Discovery Stop

New WebSocket connections without an `after` cursor start at the current event
sequence and announce it via `connection.ready`; explicit cursors still replay
persisted events. An idle disconnect terminates its database polling loop.
Discovery turns remain RUNNING through candidate planning. A cancellation monitor
interrupts both silent RPC reasoning and JSON planning, closes the runtime, and
preserves the transcript. `discovery.response.completed` publishes the chat reply
before planning; `discovery.turn.completed` means the complete turn has finished.

- Live cursor and disconnect: `carlo/api.py::events_socket`
- Whole-turn cancellation: `carlo/discovery_runtime.py::DiscoveryRuntime.run_next`, `_run`, `_complete`
- Discovery titles and terminal review: `carlo/api.py::create_discovery`, `carlo/discovery_runtime.py::DiscoveryRuntime._complete`, `../cli/discovery/terminal.go`
- Stop request: `carlo/api.py::stop_discovery`
- Live/replay and cancellation checks: `tests/test_events.py`, `tests/test_discovery_runtime.py::test_stop_interrupts_silent_reasoning_and_candidate_planning`

## Validation watchdog and live logs

Each validation command has a 30-minute wall-clock limit, independent of Pi's idle watchdog. Output goes directly to the artifact while a RUNNING validation row makes it available through diagnostics. Timeout terminates the isolated process group (TERM, five-second grace, then KILL), persists TIMED_OUT/124 and feeds the normal retry path. Stop cancels the runner once and performs the same cleanup, recording CANCELLED. Start/completion events retain command, attempt, artifact and final outcome.

Validation commands run through Bash with `pipefail`, so `&&`, pipes and redirection keep their declared meaning without hiding failed pipeline stages. Requested Xcode suites are still checked in command chains. A timed-out command is not spawned again on the unchanged checkout: simple commands use canonical argv while shell programs preserve their quoting and expansion syntax; native Git tree fingerprints include the tree left by the command. Identical repeats return REPEAT_PREVENTED/125 to Pi for correction. Legacy timeout commands are normalized again; missing old tree data is explicitly reported while conservatively adopting the current tree. Each execution preserves its own log, including recovery within the same attempt.

Denied process-group signals fall back to the owned validation leader and are
recorded in the validation log and `validation.cleanup_warning`. Cleanup failures
do not erase TIMED_OUT/CANCELLED evidence or bypass repeat prevention. A leader
still alive after bounded cleanup raises `ValidationCleanupError`: orchestration
blocks with an explicit reason instead of automatically recovering the command.

- Deadline, process lifecycle and validation: `carlo/orchestrator.py::VALIDATION_TIMEOUT_SECONDS`, `_terminate_validation`, `ImplementationPipeline._validate`
- Input identity: `carlo/orchestrator.py::_validation_command_key`, `carlo/git.py::GitWorkspace.tree_hash`
- Stop propagation: `carlo/worker.py::_run_implementation_with_stop`
- Live artifact diagnostics: `carlo/api.py::diagnostic_task_logs`

Xcode writes to the explicit `-resultBundlePath` supplied by validation commands.
CARLO archives the new bundle before returning control to the script. When the
command omits the path, Xcode writes directly to a unique artifact directory.
The PATH wrapper also covers Xcode called by nested shell scripts or test
runners. Simple absolute invocations are captured as well. Other invocations
can publish an `.xcresult` in `CARLO_TEST_REPORT_DIR`, where CARLO collects it
without duplicating a captured invocation. XCTest cases distinguish passed, failed, skipped and
missing selections; skipped required selections and runs with no executed checks
fail validation. Reports include assertion failures and sampled skip reasons with
source locations. Only result data is parsed; CARLO does not interpret Swift.

Failure feedback retains all failed checks from the latest failing attempt after
the last verified checkpoint, including command, exit code, classification and
log path. Successful trailing checks cannot displace the failure evidence sent to
Worker/Advisor. Authenticated task log reads accept validation IDs, enforce task
ownership, stay under the artifact root and return a bounded tail.

- Capture and structured evidence: `carlo/xcode_validation.py::prepare_capture`, `capture`, `read_results`, `result_summary`
- macOS development signing: `carlo/xcode_validation.py::macos_development_team` applies the configured `CARLO_XCODE_DEVELOPMENT_TEAM` during validation.
- Retry/Advisor feedback: `carlo/orchestrator.py::_validation_feedback`, `ImplementationPipeline._latest_failed_validations`
- Authenticated log reader: `carlo/api.py::validation_log`, `_artifact_tail`

## Test reports and checkpoint screenshots

Validation commands receive a per-run `CARLO_TEST_REPORT_DIR`. The report shows
JUnit cases, XCTest cases from captured bundles, and named screenshots. The API
resolves them beside the task's own validation log under the artifact root.
When a command names the project-local `.artifacts/xcode/report` directory,
CARLO also snapshots the XML and screenshots written during that validation.
Opening a completed run can recover files still in the project directory when
their write times match the run. Archived evidence survives later runs.

- Capture and reading: `carlo/test_reports.py::report_environment`, `snapshot_project_report`, `export_xcode_attachments`, `read_report`
- Task-scoped endpoints: `carlo/api.py::validation_report`, `validation_screenshot`

## Per-task model cost estimates

Only new final assistant responses are recorded. Pi receives prices from its installed OpenAI/OpenRouter chat-model catalog, including cache rates and long-context tiers. Explicit provider-reported charges take precedence; missing rates remain unknown regardless of endpoint location. Missing catalogs or prices remain unknown rather than appearing free. Applied rates and their source are captured with provider, model, profile, response identity and token counts; CARLO retains provider/catalog/legacy provenance and calculates estimates from those counters, including cache TTL and context tiers. Streaming updates and session summaries are not charged again. Failed and truncated attempts retain their already recorded usage.

Task planning, technical planning, implementation and escalation persist `model.usage` events. Discovery proposal planning is attributed when its task is created; task-linked rework chats are charged to that task. Task detail sums these events; a parent includes itself and every child, including superseded children. Response identities prevent duplicate totals. Unpriced calls stay visible alongside the known subtotal. Unattached Discovery conversations, provider invoice adjustments, hardware and electricity are not included. Recorded calls with complete counters but missing prices can be estimated on read from the current installed catalog. These recovered estimates are marked and never modify the original events; calls before usage recording began cannot be reconstructed.

- Pricing lookup and cost ledger: `carlo/model_usage.py`
- Managed Pi prices and final-response stream: `carlo/pi_runtime.py::PiRuntimeSnapshotBuilder.materialize`, `carlo/provider.py::PiProvider.run`
- Task callbacks: `carlo/api.py::continue_planning`, `carlo/orchestrator.py::ImplementationPipeline._prepare_technical_plan`, `ImplementationPipeline._pi_step_handler`
- Parent totals: `carlo/api.py::_task_view`
- Token and cost totals per exact profile/provider/model, with response deduplication: `carlo/model_usage.py::summarize_model_usage`
- Parent per-task ledger: `carlo/api.py::_task_view` groups recovered usage by the owning event's task ID, applying the same response deduplication as the aggregate. `model_cost.by_task` includes parent-only work, all children (including superseded ones) and explicit empty histories; known subtotals reconcile with the total. Subscription calls remain distinct from unknown/API cost.

## Agent selection and execution evidence

CARLO assigns jobs to its catalog profiles; Pi executes the complete assigned configuration. New assignments resolve current settings, while an existing Pi session/continuation preserves its full manifest. Changed or legacy-incomplete session configurations are rejected before launch; Discovery explicitly assigns a new session on profile changes. Tasks have no model override. Advisor plan revisions return to Worker. Expert handoffs require an explicit Advisor diagnosis of an unsuccessful Worker loop and select the whole destination profile; reaching an attempt limit never selects the expert automatically. Launch events retain a sanitized full configuration and deterministic identity; lifecycle events retain duration, retry and runtime outcome. Task detail joins actual validation outcomes to the corresponding session and keeps parent/child attribution explicit.

- Fresh profile resolution: `carlo/model_providers.py::resolve_agent_profile`
- Coding role and handoff: `carlo/orchestrator.py::ImplementationPipeline._coding_profile_id`
- Bounded Advisor contract correction and explicit failed-review retry: `carlo/orchestrator.py::ImplementationPipeline._advisor_response`, `ImplementationPipeline.run`
- Exhausted child review budget is recorded as `execution.retry_limit_reached`, with actual consultation count, configured limit and selected profile: `carlo/orchestrator.py::ImplementationPipeline.run`
- Launch evidence: `carlo/agent_activity.py`, `carlo/provider.py::PiProvider.run`
- Task detail: `carlo/api.py::_task_view`
- Legacy override removal: `alembic/versions/f7a8b9c0d1e2_agent_profile_routing.py`
- Profile limits and validation: `carlo/execution_policy.py::normalize_execution_policy`
- Policy persistence: `alembic/versions/a8b9c0d1e2f3_profile_execution_policy.py`
- Advisor profile rename, preserving identity/settings: `alembic/versions/b9c0d1e2f3a4_advisor_profile.py`
- Architectural contract: `../docs/architecture/provider-agnostic-role-orchestration.md`

## Plan approval notifications

Plan approval records the number of newly created tasks, including parent revisions approved through rework. Automatic child creation and approval stay in the event history but are skipped by Telegram, which sends one parent summary. Legacy queued approvals are recognized through the child's origin and initial revision. Execution and failure notifications keep their configured filtering and durable delivery.

- Approval and child events: `carlo/api.py::approve_plan_revision`, `carlo/api.py::_materialize_plan_subtasks`
- Summary and filtering: `carlo/telegram.py::format_event`, `TelegramNotifier.deliver_next`
- Hourly progress for the active implementation task: `carlo/telegram.py::TelegramNotifier.queue_heartbeat`, `carlo/orchestrator.py::Orchestrator.run_next`
- Advisor review of inherited validation failures: `carlo/orchestrator.py::ImplementationPipeline._escalate_work_package`, `carlo/validation_review.py::amend_validation_commands`
- Approval and validation-only resumption: `carlo/api.py::_decide_validation_amendment`

## Project artifact delivery and unified planning

Every JSON/RPC Pi launch receives a shared policy to search project Markdown for
delivery instructions and ask in Discovery when absent; no filename is mandatory.
Feature plans need an explicit delivery contract with evidence, outputs and
production/check commands included in final validation. Missing contracts block
approval and Discovery task creation. Existing approved executions are preserved.
CARLO does not infer build
commands from source. The policy text and skill hashes participate in execution
snapshots, so incompatible continuations require a new job/session.

- Shared launch policy and snapshot identity: `carlo/provider.py::PROJECT_DELIVERY_PROMPT`, `PiProvider._profile_arguments`, `PiProvider._execution_configuration`
- Agent policy: `../prompts/project-delivery.md`
- Visual direction for Discovery, feature planning, and interactive Complete: `../prompts/visual-design.md`, `carlo/discovery_runtime.py::DiscoveryRuntime._run`, `carlo/planning.py::Planner.plan`, `carlo/provider.py::PiProvider._execution_configuration`
- Unified planning and MIT attribution: `../skills/carlo-planning/SKILL.md`, `../skills/carlo-planning/NOTICE`
- Parent final validation gate: `carlo/orchestrator.py::ImplementationPipeline._validate`
- Delivery contract and readiness gates: `carlo/planning.py::DeliveryContract`, `require_delivery`, `Planner.plan`; `carlo/api.py::approve_plan_revision`, `validate_task_proposal`
- Retire Superpowers while preserving artifacts/history: `alembic/versions/c0d1e2f3a4b5_retire_superpowers.py`

## Versioned downloads

The planner declares exact files in `metadata.delivery.artifacts`; legacy and
checkout-only plans keep an empty list. After the last technical slice and the
parent's final validation, the pipeline archives those files against its verified
checkpoint. Missing/invalid files block delivery with `delivery.failed` evidence.
Only explicit regular files are copied, through no-follow directory descriptors;
symlinks, hard links and special files are rejected. Private copies and SHA-256
metadata survive subsequent builds. Publication events provide the authenticated,
paginated Download catalog; no source directory is exposed over HTTP.

- Contract: `carlo/planning.py::DeliveryArtifact`, `DeliveryContract`, `require_delivery`
- Capture and immutable copies: `carlo/downloads.py::archive_delivery`, `_copy_artifacts`
- Final execution/recovery hook: `carlo/orchestrator.py::ImplementationPipeline._publish_delivery`
- Authenticated list/download: `carlo/api.py::list_downloads`, `download_artifact`
- Explicit legacy-file import, without a validation claim: `carlo/api.py::import_download`
- Manual integration commands: `carlo/actions.py::load_catalog` and `carlo/action_runner.py::ActionExecutor`; project definitions live in committed `carlo-actions.yaml`.

## Action pipelines

The existing Action queue runs explicit GitHub workflows and managed test and production releases.
`carlo/resources.py` handles inventory, encryption, project bindings and probes.
`carlo/pipelines.py` handles plan approval, checkpoint dispatch, preview and failure review.
`carlo/pipeline_runner.py` executes act, BuildKit Jobs, Helm and rollout checks.
See `tests/test_pipelines.py` and `../docs/operations.md`.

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

## Replan instructions and slice checkpoints

The parent and technical replan requests accept an optional planner note. The request event retains the note and the planner receives it with the existing replan context.

The child task action stops the current attempt, queues a new technical plan from its approved feature, and restores the parent checkout to the last verified slice. Unverified edits are kept as a patch. A pending unapproved revision is superseded by the new plan. Each passing slice is committed before the next slice starts; file scope covers every slice of the child task.

- Actions and events: `carlo/api.py::replan_subtasks`, `carlo/api.py::replan_technical_task`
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

Changes outside suggested files and declared deviations continue through validation. Schema-valid technical revisions are applied automatically and return to Worker, with before/after fields retained as warnings in the same transaction. Contract errors return to the Advisor within its configured response attempts and identify conflicting paths. Child warnings are also attached to the parent; task detail retrieves their complete history independently of the recent activity limit. Schema and project-boundary checks remain enforced.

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

Profile effort and model capabilities determine Pi reasoning for every provider. Provider names and endpoint locations do not force effort or reasoning off. Explicit empty tool permissions disable Pi tools rather than enabling defaults.

- Catalog parsing: `carlo/model_providers.py::parse_openai_models`
- Effective profile: `carlo/model_providers.py::resolve_agent_profile`
- Pi model configuration: `carlo/pi_runtime.py::PiRuntimeSnapshotBuilder.materialize`
- Large PNG reads on macOS: `../extensions/carlo-execution-guard.mjs::fullResolutionJpeg`

## Agent context limits

The model catalog or a model override supplies the context window; models without either cannot be selected. Each profile may set a power-of-two cap of at least 16k; runtime reserve and recent-context settings determine the usable input and the implementation context pack budget.

- Runtime policy: `carlo/model_providers.py::resolve_runtime_policy`
- Context pack allowance: `carlo/model_providers.py::context_pack_budget`
- Planner target: `carlo/model_providers.py::implementation_planning_target`
- Execution: `carlo/orchestrator.py::ImplementationPipeline.run`
- Settings API: `carlo/api.py::_profile_view`, `carlo/api.py::update_agent_profile`

## Truncated model output

A final response with `stopReason: length` reached the per-response output
limit and cannot advance a slice. Worker attempts preserve their checkout and
can try one fresh, focused session. A repeat or a truncation after the soft
tool budget goes through the existing Advisor policy for child tasks. Other Pi
jobs retain the bounded continuation of their existing session.

- Detection and bounded continuation: `carlo/provider.py::_final_output`, `PiProvider.run`
- Worker recovery and Advisor handoff: `carlo/orchestrator.py::ImplementationPipeline.run`
- Per-attempt evidence: `carlo/api.py::_attempt_view`, `carlo/model_usage.py::model_usage_event`
- Execution activity: `carlo/orchestrator.py::ImplementationPipeline._pi_step_handler`
- Regression coverage: `tests/test_provider.py::test_output_limit_continues_saved_work_before_returning_success`, `test_repeated_output_limit_raises_instead_of_returning_partial_success`

## Pi-owned source inspection

Pi reads and interprets source with its tools, including checking whether suggested paths exist and are files or directories. CARLO passes the approved Brief, work contract, suggested paths and optional location hints, while checking metadata size and project boundaries (including resolved symlink targets). Filesystem existence and type do not block the handoff. No source content, language parsing or symbol extraction is performed when building implementation instructions.

- Instruction handoff and path checks: `carlo/context_pack.py::build_context_pack`
- Planning and implementation invocation: `carlo/orchestrator.py::ImplementationPipeline._prepare_technical_plan`, `ImplementationPipeline.run`
- Agent responsibilities: `skills/carlo-planning/SKILL.md`, `skills/carlo-runtime/SKILL.md`

## Planner skill isolation

Pi sessions disable global skill discovery while keeping Carlo's explicit profile skills and packages. The plan profile keeps Carlo's planning skill and excludes the Superpowers package, whose approval flow conflicts with Carlo's JSON planning contract. Other profiles keep their configured packages.

- Pi launch flags: `carlo/provider.py::PiProvider.run`, `PiProvider.open_conversation`
- Package resolution: `carlo/model_providers.py::resolve_agent_profile`

## macOS unattended UI-test setup

`carlo/worker.py::wait_for_worker_ready` blocks dispatch until Pi, the required
local providers and macOS checks pass. The board and Telegram show transitions
between `worker.blocked` and `worker.started`. A native UI
validation blocked by host permissions can resume on the saved checkout.
App Management, runner Accessibility and keychain grants remain process-specific.

- Pi idle timeout evidence: `carlo/macos.py::capture_desktop`, `carlo/agent_activity.py::record_agent_event`, `GET /api/tasks/{task_id}/timeouts/{sequence}/screenshot`
- Startup snapshot: `carlo/maintenance.py::record_startup`, `GET /api/settings/worker-startup`
- Host checks and intervention signals: `carlo/macos.py`, `carlo/orchestrator.py::Orchestrator.run_next`
- Status and report: `carlo/production.py::report_mac_checks`
- Deploy integration: `carlo/production.py::main`, `scripts/carlo-service.sh::check`
- Operator commands: `Makefile::mac-check`, `docs/operations.md::macOS permissions for app builds and UI tests`

## Provider balance adapter

`carlo.provider_balance` is a standalone module with no database, routing, catalog,
logging or credential-decryption dependency: the caller decrypts the credential via
`CredentialCipher` before calling. Classification uses only `kind` and `base_url`
(name and slug never participate): `pi-subscription` returns `subscription` and
unknown providers `unsupported` without any network call. Only `openai-compatible`
over HTTPS with exact hostname `openrouter.ai`, no userinfo, port absent or 443 and
base path `/api/v1` triggers a live read. Malformed URLs are total: a non-numeric
port raises `ValueError` on `urlsplit(...).port` access and is caught, returning
`unsupported` without invoking the transport. A missing credential yields
`credential_missing` without invoking the transport.

The live path performs a single GET to the fixed `https://openrouter.ai/api/v1/credits`
with a bearer header. The default transport uses `http.client` in a worker thread,
sets an explicit timeout, reads at most `max_bytes + 1` bytes and never follows
redirects; 3xx responses are rejected as `redirect_blocked`. Amounts are parsed with
`Decimal` (no `float`), must be finite numeric fields within a digit limit, and are
additionally bounded by explicit magnitude limits (`MAX_INTEGER_DIGITS`,
`MAX_FRACTION_DIGITS`) checked before subtraction and formatting, so huge exponents
map to `invalid_response` instead of allocating unbounded strings.
`remaining = total_credits - total_usage` is computed by `_exact_subtract`, which
rescales both operands to a common scale with plain integer arithmetic: exact even
when the operands have very different exponents or magnitudes (e.g.
`1e20 - 0.01 = 99999999999999999999.99`), with no context precision or rounding.
All failures map to stable sanitized codes (`credential_missing`,
`credential_unavailable`, `timeout`, `network_error`, `redirect_blocked`,
`http_error`, `response_too_large`, `invalid_response`) that never include
exception text, tokens or response bodies.

The admin route `GET /api/settings/model-providers/{provider_id}/balance`
(`carlo/api.py::model_provider_balance`) exposes the adapter under the existing
`require_admin` dependency. A missing provider is 404; an unauthenticated caller
is 401 and a non-admin is 403, and no credential is decrypted and no transport
call happens before authorization succeeds. The credential is decrypted only
when `is_openrouter_provider(kind, base_url)` recognizes the provider, using
`model_providers._provider_api_key`; a decryption failure becomes the sanitized
`credential_unavailable` error result instead of a 500. Subscription, unknown
and hostile-URL providers are passed with `credential=None` and never decrypt
or call the network. Every 200 response (available, subscription, unsupported
or error) carries `Cache-Control: no-store` and returns only the normalized
fields `status`, `currency`, `total_credits`, `total_usage`, `remaining`,
`checked_at` and `error_code`; the balance is never added to the provider
listing, the catalog refresh payload, events or logs, and nothing is persisted.

- Normalized result and adapter entry point: `carlo/provider_balance.py::BalanceResult`, `read_provider_balance`
- Public classification and sanitized error constructor: `carlo/provider_balance.py::is_openrouter_provider`, `error_result`, `ERROR_CODES`
- Injectable transport and default HTTPS-only implementation: `carlo/provider_balance.py::BalanceTransport`, `DefaultBalanceTransport`
- Provider classification: `carlo/provider_balance.py::_is_openrouter`
- Exact decimal subtraction and magnitude bounds: `carlo/provider_balance.py::_exact_subtract`, `_parse_amount`, `MAX_INTEGER_DIGITS`, `MAX_FRACTION_DIGITS`
- Admin balance route with conditional decryption and no-store: `carlo/api.py::model_provider_balance`
- Offline unit checks with a fake transport: `tests/test_provider_balance.py`
- Admin API checks (auth 401/403/404, fake transport, secret-free responses): `tests/test_model_provider_api.py`
