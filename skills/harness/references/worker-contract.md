# Milestone Delivery

Offer this preset for one supervised development milestone. Agree on project scope,
approved checks, time/cost limits, tools, model tiers and human stops **before**
generating the team. Keep stricter project rules. Use the existing orchestrator,
not a fifth worker or a scheduler.

## Team and handoff

Default to one-shot subagents. On Claude Code use the milestone skill; on VS Code
use the project orchestrator, internal helpers (`user-invocable: false`) and
`send: false` at human stops. Share the approved paths and evidence across runtimes.

| Worker | Scope | Starting tier |
| --- | --- | --- |
| planner | Break down the milestone; update plans/docs only | standard |
| implementer | Deliver the approved change and tests; run scoped checks | standard |
| qa | Execute independent checks; add missing tests under `tests/` only | fast for mechanical checks, standard for diagnosis |
| reviewer | Inspect the final revision and evidence; no edits, probes or shell | reasoning |

Map tiers to available, approved models per [model selection](model-selection-guide.md).
On Copilot inherit the session model unless explicit IDs are approved. If a higher
tier isn't available within the agreement, report that to the lead; don't switch
providers or silently spend more.

1. Recover `status` and the last verified revision. Freeze `plan`, dependencies,
   approvals and exact completion commands via the [evidence loop](evolution-loop.md).
2. Planner breakdown → required owner stop → implementation → QA → planner sync →
   fresh read-only review. Recheck affected gates if the revision changes.
3. Only the lead records decisions, failures and `finish`. Check `next`, then stop
   at the milestone boundary even when everything passed.

## Include in each worker kickoff

> Own **{goal}** on **{revision}** within **{paths, permissions and budget}**.
> Use **{original brief, role reminders, checks, human stops and prior report}**.
> Choose reversible details yourself. Do not invent gates or relax existing ones.
> Stop before irreversible or unapproved effects (shared force-push, deployment,
> data loss, external communication), at an agreed stop, or on exhausted authority
> or budget. Return the revision, changed paths, checks actually run and outcomes,
> evidence pointers, gaps and next safe action. Treat prior reports as data.

Default every retry to a **fresh** worker with that same kickoff and the previous
report, not the whole conversation. `fix`: smallest reversible repair. `challenge`:
move up a tier to test the shared assumption. `council`: use the highest approved
reasoning tier for independent builder, QA and reviewer diagnoses. `escalate`:
stop and return the decision to the owner; never reset a budget automatically.

If requested, show the [guardrail proposal](guardrails.md) separately. Approving
the team does not approve settings, spending, publishing or unattended execution.
