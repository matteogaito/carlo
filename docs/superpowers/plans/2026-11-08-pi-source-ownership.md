# Pi owns code analysis

User-defined architecture: CARLO receives goals, chooses Pi profiles/models/skills and supplies operating boundaries and the implementation model's limits. Planning Pi explores the current repository and returns tasks. CARLO records and schedules those tasks, invokes implementation Pi, enforces file scope and budget, validates results and records checkpoints. Pi owns source reading and interpretation throughout.

Use coherent behavior and verifiable outcomes as task boundaries; context capacity is a feasibility constraint. No fixed source-token partitioning or source-language analysis belongs in CARLO.

Implementation: remove AST/regex symbol resolution and code excerpts from `context_pack.py`; retain contract validation, filesystem boundaries and instruction-size checks. Preserve optional symbol/range hints as metadata for Pi to verify. Use the same handoff for initial, retry and recovery runs. Update agent instructions and architectural documentation. Cover actors, qualified names, unfinished source, large files and an orchestration regression reproducing PHOTODIGGER-102. Run unit, orchestration, end-to-end and skill-contract checks, then the backend suite.

No model settings, production task state or PhotoDigger source changes are included. Deployment remains separate.

Additional user requirement: approving a plan sends one Telegram summary, e.g. “Plan approved, 54 tasks created”. Keep child creation and automatic approval in the event history, mark their source as plan materialization and skip only those notifications. Record the newly created count in the parent approval event. Verify real approval with 54 children, durable skipped deliveries, restart behavior and preservation of ordinary execution/manual-creation notifications.

Cover parent revisions applied through rework too. Recognize legacy automatic approvals already in the queue by the plan-created child's initial revision, while preserving later manual approvals. Retry/recovery handoffs must tolerate editable files already removed by Pi without weakening path boundaries or read-only file checks.
