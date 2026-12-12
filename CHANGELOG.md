# Changelog

## Unreleased

- Download keeps task-linked copies of declared deliverables and explicitly
  imported artifacts, with checksums and validation provenance where available.
- Task details show failure logs and output-limit evidence. Replan accepts
  operator instructions and preserves completed work.
- CARLO preserves explicit Xcode result paths and collects test results from
  shell scripts and harnesses for the Test Suite.
- macOS development builds in CARLO validation can inherit an Apple Developer
  team configured once on the host. Interactive deploy asks for the team
  when one is missing.
- Telegram failure and block notifications show the recorded failure cause
  and why CARLO stopped when a retry limit was reached.

## [0.2.0] - 2026-12-07

### Build 5 - 2026-12-08

- Pi on macOS strips duplicate image payloads from large PNG reads and uses a
  maximum-quality, full-resolution JPEG when the PNG itself exceeds the inline
  budget. The source files are preserved.
- The version in the footer opens a history of releases and builds, with notes
  from this changelog.

### Build 4 - 2026-12-08

- Delivery guidance requires isolated Compose stacks for automated tests and
  run-scoped cleanup after interruption.

### Build 3 - 2026-12-08

- Task details show actions and the test suite in the header.
- The Advisor can propose replacements for failing parent validation commands.
  The parent and child show the diagnosis and the command changes. Approval
  resumes validation on the existing checkout.

### Build 2 - 2026-12-07

- Telegram sends an hourly update for the active task with its attempt, plan step,
  latest verified checkpoint, recent validation results, and any running command.
  The schedule survives a worker restart.
- Test reports open from the task in a dedicated browser tab with checks and
  screenshots grouped by run.
