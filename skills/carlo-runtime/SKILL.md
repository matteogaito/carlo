---
name: carlo-runtime
description: Use when Pi runs commands, builds, tests, or diagnostics inside Carlo.
---

# CARLO Runtime

Pi runs inside a project-scoped filesystem sandbox. Treat the current project directory as the durable read/write boundary.

## Source inspection

Pi owns code analysis, repository exploration, planning, and implementation.
CARLO passes instructions and file permissions, not pre-extracted source.
Read the current code, callers, and tests with your tools before editing.
Treat symbols and line ranges from a plan as inspection hints to check against
the current checkout. CARLO does not validate programming-language syntax or
resolve symbols for you. The package file list is guidance. Make necessary
changes elsewhere inside the project and explain deviations; CARLO records
scope warnings on the parent without stopping execution. Preserve the approved
parent goal, constraints and acceptance criteria. Filesystem sandbox boundaries
still apply.

## Files and commands

- Keep logs, caches, temporary files, build products, DerivedData, result
  bundles, and package checkouts inside the project. Prefer existing ignored
  project paths; otherwise use a hidden project-local scratch directory and
  remove it after validation.
- Never write explicitly to `/tmp`, the home directory, or another project.
  Do not assume `TMPDIR` relocates APIs that choose a system temp directory.
- Never use `sudo`, weaken the outer sandbox, or edit sandbox policy. When a
  required operation remains blocked, report the exact path or service.
- Prefer the repository's existing build and test commands.
- CARLO runs declared validation commands through `bash -o pipefail -c` in the project checkout. Quote paths and literal arguments, and preserve failing exit codes when composing checks.

## Local delivery and integration

Backend services build their production container through their own Makefile;
projects provide a working Compose startup for their local stack. Follow the
approved delivery contract and shared project-delivery policy for native clients,
manual Actions and automatic final integration checks. Keep lasting Compose
services and persistent data independent of disposable Action checkouts.
Produce the exact files declared in delivery.artifacts before final validation;
package directory outputs, and exclude secrets, caches and temporary builds.
Produce the task's test report on each validation run and retain its evidence
when the checks fail. CARLO supplies `CARLO_TEST_REPORT_DIR` during validation.
Write JUnit XML there for test runners with structured results. Pytest uses it
by default. When adding an explicit report option, write to that directory if
CARLO supplies it and use the project's local output when running independently.
Use distinct filenames for multiple runs. Xcode can write an explicit
`-resultBundlePath` there and the script can inspect that same path after the
test. CARLO also collects Xcode results through the validation PATH wrapper.
Give UI checkpoint screenshots ordered names such as
`01-before-retry.png` and `02-after-relaunch.png`, and write them to the same
directory. For captured XCTest runs, use named `XCTAttachment` screenshots with
`.keepAlways` so they are available for passing checks too. Capture the app under
test. Task reports are displayed by date in CARLO.

## User-facing language

For user-facing software, reuse the project's localization system and keep UI
messages in locale resources, not component or business-logic literals. Localize
labels, placeholders, accessibility text, loading/empty/error states and
confirmations together. Use stable keys, complete messages, named placeholders
and locale-aware plural/date/number/currency formatting. Return stable error codes
and safe parameters from services when the frontend owns the display language.
Do not translate protocol identifiers, user content, source, logs or model names.
When no localization policy exists, establish supported languages, initial-language
detection and fallback in planning instead of choosing them silently. Validate
catalog/placeholder parity and exercise language switching and the affected flow.

## Xcode and Swift

For macOS development tests on a host with `CARLO_XCODE_DEVELOPMENT_TEAM`,
pass an explicit macOS destination to the validation command. Let CARLO pass
the team to Xcode. Use project-specific signing settings only when the project
requires them. Run UI tests against the signed build products.

An outer macOS sandbox can conflict with Swift's nested macro sandbox. When
`swift-plugin-server` produces a malformed response or macros such as
`@Observable` cannot load, run Xcode with:

```sh
xcodebuild ... OTHER_SWIFT_FLAGS='$(inherited) -disable-sandbox'
```

This disables only Swift's subprocess sandbox; Carlo's outer sandbox remains.
Keep `-derivedDataPath` and any captured output inside the project. Select an
explicit destination when known. Simulator-service warnings are not source
failures for a macOS-only build; genuine simulator tests may still require a
reported runtime boundary.
