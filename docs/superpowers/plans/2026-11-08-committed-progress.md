# Recognize committed implementation progress

Approved direction: agents may commit after testing. Carlo must validate their result and advance rather than interpreting a clean index as no work.

- Extend GitWorkspace diff/hash and path queries with an optional baseline commit, preserving existing HEAD-based behavior by default.
- For a subtask, compare against its most recent verified attempt checkpoint; otherwise use the previous subtask checkpoint or the parent branch's common ancestor with the integration branch. Keep the baseline across retries and exclude partial/unverified checkpoints.
- Use that same baseline for progress detection, file-scope enforcement and retry fingerprints. Preserve committed work; validation remains Carlo's responsibility.
- Test committed/mixed Git changes, committed out-of-scope writes, committed validation failures, retries and existing committed work after a restart. Run focused checks and the backend suite.
- Update the backend semantic index. Do not deploy or restart PHOTODIGGER-94 as part of this change.

Completed: the Git helpers accept a comparison commit and the subtask pipeline selects it from verified history, never from partial checkpoints. The committed-change regressions reproduced the original failure before the fix. Verification: 65 focused Git/orchestration tests passed; the complete backend suite passed 351 tests. Independent code review found no actionable issues. No production task state or PhotoDigger files changed; deployment remains separate.
