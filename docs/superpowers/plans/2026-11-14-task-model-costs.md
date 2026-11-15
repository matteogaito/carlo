# Task model cost accounting

**Goal:** Record model usage from activation onward, show the estimated API cost of each task, and include child costs in the parent total. Do not reconstruct historical usage.

**Approach:** Reuse Pi's final assistant usage events and its installed pricing catalog for OpenAI and OpenRouter, including cache rates and context tiers. Preserve unknown prices as unknown; local OMLX API calls have zero provider charge. Snapshot model, provider, profile, tokens, cost and pricing source per response. Record failed attempts as well as successful ones. Avoid counting streaming updates and repeated summaries.

**Scope:** Provider event streaming, resolved model pricing, Pi runtime snapshot, task/technical planning and Discovery draft/rework callbacks, task creation attribution, task detail aggregation/API and frontend display. No new dependencies, billing integration, currency conversion, historical backfill or change to escalation routing.

1. Add failing tests for pricing lookup, per-response usage and parent aggregation, including unknown pricing and failed calls.
2. Resolve pricing from the installed Pi catalog and provider metadata; pass it into Pi's managed model snapshot instead of synthetic zero rates.
3. Emit and persist a model usage event for final assistant responses in task planning, technical planning, implementation and escalation.
4. Add task detail totals, model breakdown and explicit incomplete-cost coverage; sum the parent and all its children without counting session summaries again.
5. Add the task UI, tests and semantic code index. Run backend tests and frontend tests/build; check the final diff. Do not restart PHOTODIGGER or alter existing model assignments.

**Limits:** Costs are estimates from the captured catalog rates, not provider invoices. Electricity, hardware, subscription discounts, unattached Discovery chats and unreported usage are outside the total. Missing pricing remains visible. The clock starts with new recorded responses after deployment.
