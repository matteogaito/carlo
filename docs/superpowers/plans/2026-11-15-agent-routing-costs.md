# Agent selection and recorded costs

The task must not own a model override. Each invocation resolves the current
configuration of its selected agent profile. Escalation hands coding to the
coder-expert profile, including tools, effort and skills. Diagnosis remains a
separate invocation of the escalation profile.

- Remove the task selector, endpoint and model column, preserving legacy expert
  handoffs as routing events. Settings retain profile model selection.
- Resolve profiles before each execution, including retries and Discovery turns.
  Persist actual agent and model selection and expose them in task detail.
- Fix installed Pi catalog discovery and compute estimates from token counters.
  Recover eligible recorded unknown estimates in a read-only projection.
- Verify routing changes, profile changes between executions, UI, costs and
  migrations with focused regressions followed by the existing suites.

Do not deploy, restart, resume tasks or make paid model calls. The user controls
the production restart.
