# Supervise commands launched inside Pi

The user requires the same 30-minute command limit for Pi tools, including commands that leave background children after their shell exits or times out. Do not override pi-sandbox's bash tool or weaken filesystem/network policy.

Use the existing execution-guard tool_call hook to cap bash timeouts and wrap commands in a trusted stdlib Python runner. Keep the original sandboxed tool implementation. The runner starts an isolated command group and an independent guardian: terminate the group on timeout, abnormal runner death, or Pi owner exit. Normally returned background work remains bounded by the original deadline and owner lifetime. Report lifecycle events to a project-local JSONL file; Carlo tails it into task events. Preserve shorter explicit tool deadlines.

Materialize only this trusted runner into the already isolated runtime bin directory and grant read access only to bin, not model credentials. The guardian cannot signal arbitrary PIDs from project-provided logs; it only signals the group it spawned. Tests use real foreground/background processes and abrupt wrapper termination, plus extension mutation, runtime snapshot and provider event ingestion checks.

Operational recovery already authorized: terminate positively identified Xcode command groups older than 30 minutes; do not use global pkill against PhotoDigger. The cleanup reduced the old test population to the currently active recent run. Earlier backend suite had four timing failures while the host was overloaded; rerun after cleanup and after implementation.
