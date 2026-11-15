# Avoid unchanged validation repeats after timeout

User requirement: a timed-out command must inform Carlo/Pi and must not run again without an intervention. Keep source interpretation in Pi, not regular expressions in Carlo.

Record the native Git tree SHA (tracked plus non-ignored pending files) with each validation start/completion. For the same task and exact command, compare the latest timeout/repeat-prevention record with the current tree. If unchanged, record REPEAT_PREVENTED/125 without spawning the process; return the failure to Pi for diagnosis. A source or command change allows another validation. A legacy timeout without a recorded tree is conservatively prevented once while adopting the current tree for future comparisons, explicitly reporting this uncertainty.

Tests run real commands and verify absence/presence of their filesystem side effects. Cover source edits, command edits, old timeout events without a tree and existing watchdog cancellation behavior. Run backend suite and review. Do not interrupt PHOTODIGGER-117's currently active attempt just to install this follow-up.

Review corrections: canonicalize legacy command strings too; compare against the tree left after timeout cleanup so test-generated files cannot masquerade as a Pi intervention; give repeat/recovery runs distinct log paths. All cases were reproduced by failing tests, then fixed.
