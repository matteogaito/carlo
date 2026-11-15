# Validation watchdog

User-authorized limit: each individual validation command has a maximum wall-clock duration of 30 minutes. On expiration terminate its process group, retain output, record `TIMED_OUT`/124, and let the existing validation failure/retry path handle it. Stop/cancellation must also terminate the validation group. Use the existing five-second termination grace, then SIGKILL remaining group members.

Persist the validation row as RUNNING before launching the command and write output directly to its artifact while it runs, making diagnostics available before completion. Record command start/completion events and final classification. No new dependency, database migration or product setting is needed.

Tests use actual isolated subprocesses (including children ignoring SIGTERM) with a shortened test-only deadline; verify live diagnostics, timeout and user stop cleanup. Run focused orchestration/stop tests, then the full backend suite and an independent review.

Review found and reproduced two edge cases: timeout output containing `0 failed` must still fail, and Stop during the timeout's TERM grace must finish process cleanup. Nonzero exits now always contribute at least one failure; cleanup is shielded and awaited before cancellation is recorded. All three real-process timeout/stop cases pass.

Immediate recovery was authorized: terminated the confirmed hung xcodebuild PID 66617 and its two contemporaneous PhotoDigger test hosts, PIDs 66662 and 66670. Confirmed all three gone and PHOTODIGGER-117 resumed IMPLEMENTING automatically. No production database values were manually changed.

Final verification: 366 backend tests passed in 138.09s; deployment completed successfully, health endpoint returned ok, and recovered PHOTODIGGER-117 emitted validation.started with timeout_seconds=1800 (new isolated xcodebuild PID 78086). Old validation PID 91696 and its identified Xcode/test hosts were gone after service restart. The underlying Xcode test hang is not claimed fixed.
