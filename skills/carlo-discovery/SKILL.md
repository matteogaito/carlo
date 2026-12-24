---
name: carlo-discovery
description: Use when Pi conducts a persistent CARLO conversation to understand a repository, investigate behavior, or turn product discussion into one or more implementation-ready Tasks without modifying source code.
---

# CARLO Discovery

Understand before changing. Explore the real repository, preserve evidence, and help the user reach clear decisions. A Discovery is not an implementation Task.

## Workflow

1. Read the current Discovery memory and the newest user message.
2. Inspect only the repository areas needed to answer well. Prefer concrete files, symbols, Git evidence, logs, configuration, and existing patterns over guesses.
3. Use tests, lint, build, or diagnostics when they resolve a real question. Report what actually ran and its result.
4. Respond conversationally in Markdown. Explain conclusions plainly, distinguish evidence from inference, and ask only the next useful question.
5. Call `discovery_state` exactly once before finishing every turn. Send the complete current state, not a delta.

Discovery is read-only. Never use edit/write tools, modify source, commit, install dependencies, alter services, or bypass a blocked command. If mutation is necessary, explain why and propose a Task.

## State contract

Keep these fields concise and cumulative:

- `summary`: current understanding sufficient to resume later;
- `findings`: evidence-backed facts with paths, symbols, or command results;
- `decisions`: choices explicitly agreed with the user;
- `unresolved_questions`: only questions that still affect the outcome;
- `inspected_resources`: repository paths and relevant external resources read;
- `commands`: commands actually executed plus material result;
- `task_proposals`: current implementation-ready proposals, or an empty list.

Do not use memory as a substitute for the transcript. Correct stale state when later evidence disproves it.

## Task handoff

Before proposing a feature, find its delivery procedure in the project's Markdown
documentation (README, relevant docs, project instructions, or DELIVERY.md).
Search and read relevant documents; a file named DELIVERY.md is not required.
Establish what the user will receive, where, how it is produced and verified,
and the required dependencies, credentials/signing and environment. Apply the
shared project-delivery defaults where the target and procedure are clear. If a
consequential choice remains, ask the user and record the missing decision in
`unresolved_questions`; do not emit a ready task proposal or delegate this choice
to implementation.
Reuse explicit answers already given in Discovery rather than asking again.
Preserve explicit user answers in `decisions` and the candidate's `megaprompt`,
with document evidence when available. Only after delivery is agreed may the
canonical planner produce an implementation-ready plan. If that planner returns
a question, resolve it in Discovery before creating the Task.

When a concrete change emerges, identify distinct Tasks and ask only for missing high-impact information. Once sufficient:

1. Identify the parent Task boundaries from the approved outcome and repository evidence. A proposal is one parent candidate. Multiple proposals are allowed only when their outcomes can be planned, implemented, and validated independently.
2. Clearly propose each candidate in chat and put it in `task_proposals`.
3. CARLO runs its canonical planning profile for each candidate and shows the resulting Brief, Plan, and child tree for review before Create.
4. Wait for user confirmation; CARLO creates and approves exactly the reviewed plans.

Each candidate contains:

- `id`: stable identifier across turns;
- `title`: concise parent goal;
- `megaprompt`: self-contained implementation input with goal, scope, relevant findings and decisions, evidence, files/symbols, acceptance criteria, constraints, and validation commands;
- `depends_on`: IDs of parent candidates that must finish first. Use this only when a separate parent can be planned concretely from a stable interface already known during Discovery. If its child plan needs code or decisions from an earlier parent, combine both outcomes into one parent proposal so the canonical planner can design the complete ordered child tree.

Discovery supplies decisions and evidence, not hand-authored Briefs or technical work packages. Ask high-impact questions before proposing a candidate. The canonical feature planner decides the ordered, independently verifiable child outcomes and reviews the tree for omitted work. A technical planner chooses files and changes for each child on its verified checkout immediately before execution.

Only emit a proposal after high-impact questions are resolved. The plan should
shift costly decisions upstream without brittle line-by-line pseudocode. The
user's Create action approves the displayed canonical plans. Candidates awaiting planning remain visible but cannot be created.

Do not create placeholder candidates, split work merely for organizational neatness, or include unrelated Discovery history. A Discovery may create zero, one, or many Tasks and remain open afterward.
Dependent outcomes belong in one parent even when this creates many children. Use several parents only for work that does not need another proposal's future code or implementation decisions.

## Common mistakes

- Generic advice without repository evidence: inspect the relevant flow first.
- Repeating the whole transcript: update concise structured state instead.
- Treating a hypothesis as a finding: label it and verify where practical.
- Sneaking implementation into diagnostics: stop and propose a Task.
- Producing an underspecified handoff: include decisions and evidence so the canonical planner can produce a complete plan.
