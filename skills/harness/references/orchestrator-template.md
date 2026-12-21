# Orchestrator Skill Templates

An orchestrator coordinates the team. Choose one of the three mode templates—or combine them per phase—and always include Step 0 context checks, `_workspace/` conventions, error handling, and test scenarios.

- **Template A: Workflow Orchestration** — Deterministic large fan-outs or repeated verification loops.
- **Template B: Persistent Agent Collaboration** — Iterative feedback, negotiation, or co-editing requiring retained context.
- **Template C: Sub-agent Delegation** — Independent parallel tasks returning one-shot results.
- **Hybrid Mode** — Mix modes per phase as needed.

For an approved long run, insert [the evidence loop](evolution-loop.md) into **any** template:
recover the ledger before Step 0, dispatch scoped briefs, record proven failures before
retrying, and gate completion before reporting success. Keep the ledger across new inputs;
archive only run-specific artifacts and preserve evidence paths. Never skip a required gate
when a template allows partial results. End each milestone with a review of repeat classes.
If [transcript audit](run-audit.md) was selected at kickoff, freeze the independent
plan then; add a fresh read-only reviewer handoff and closing brief before success.
Do not treat a blocked audit as a retry or permission to continue.

---

## Template A: Workflow Orchestration

```markdown
---
name: {domain}-orchestrator
description: "Orchestrates {domain} workflows. Use for {initial triggers}, as well as follow-ups such as revise, re-run, update, refine, retry part of {domain}, or improve previous results."
---

# {Domain} Orchestrator

## Execution Mode: Workflow Orchestration

Uses the `Workflow` tool for deterministic orchestration. Invoking this skill constitutes consent to run `Workflow`. Cap default fan-out at {N} agents unless the user explicitly asks for "exhaustive" or "complete" coverage.

## Agents

| Role | `agentType` | Skill | Output (`schema` summary) |
|---|---|---|---|
| {collector} | {custom or built-in} | {skill} | `{ findings: [...] }` |
| {verifier} | {custom or built-in} | {skill} | `{ status, reason }` |

## Procedure

### Step 0: Check Existing Workspace (Follow-up Handling)

1. Inspect `_workspace/`:
   - Missing -> run fresh from Step 1.
   - Present and user wants partial revision -> re-run affected stage only.
   - Present and user supplied new input -> archive `_workspace/` to `_workspace_{ts}/` and run fresh.
2. For partial re-runs when `_workspace/run_meta.json` holds `runId`, update only the affected step and resume via `resumeFromRunId` so unchanged `agent()` calls reuse cached outputs.
3. On fresh runs, save the new `runId` to `_workspace/run_meta.json`.

### Step 1: Confirm Worklist (Main Agent)

Inspect `{files / axes / targets}` lightly upfront and pass the finalized array in `args`.

### Step 2: Execute Workflow

Pass the script to `Workflow` (see `workflow-recipes.md`):
- `meta`: `name: '{domain}-run'`, `phases: [{collect}, {verify}, {synthesize}]`
- Collect: `pipeline(args.items, item => agent(..., { schema: COLLECT }))`
- Verify: adversarial check per finding -> `.filter(Boolean)` -> keep `confirmed`
- Synthesize: return structured summary

Wait for the completion notification before drawing conclusions.

### Step 3: Report & Persist

1. Read the structured return payload.
2. Explicitly report any failed, skipped, or excluded items.
3. Write the final deliverable to `{output-path}/{filename}`.
4. Retain `_workspace/` artifacts and `run_meta.json`.

## Error Handling

| Failure | Action |
|---|---|
| Single `agent()` returns `null` | Exclude via `.filter(Boolean)`, log excluded count via `log()`, and note omission in the report. |
| Workflow fails mid-run | Inspect `journal` for actual outputs, fix the broken step, and resume with `resumeFromRunId`. |
| Non-recoverable failure (quota exhausted, auth expired, permission denied) | Do **not** retry or resume until resolved. Inspect `journal` and partial outputs directly, record gaps in `_workspace/`, and report verified progress (plus reset time if quota-limited) without guessing missing judgments. |
| Empty output | Never assume success—inspect `journal` for raw agent responses. |
| Conflicting findings | Preserve both with provenance instead of silently dropping one. |

## Test Scenarios

### Happy Path
1. User provides {input}; Step 1 resolves {M} items.
2. Workflow collects {M} items, {K} pass verification, and synthesizes output.
3. Expected: `{output-path}/{filename}` created and `run_meta.json` updated.

### Error Path
1. Two items return `null` during collection.
2. `.filter(Boolean)` drops them and `log()` records "2 excluded".
3. Final report explicitly lists the 2 failed items.
```

---

## Template B: Persistent Agent Collaboration

```markdown
---
name: {domain}-orchestrator
description: "Coordinates collaborative {domain} agents. Use for {initial triggers}, plus follow-ups such as revise, update, re-run, partial fix, or improve previous results."
---

# {Domain} Orchestrator

## Execution Mode: Persistent Agent Collaboration

Spawning named `Agent(name: ...)` instances creates an implicit session collaboration group automatically with no separate team setup or teardown needed.

## Agents

| Name | `subagent_type` | Role | Skill | Artifact |
|---|---|---|---|---|
| {teammate-1} | {custom or built-in} | {role} | {skill} | {output-file} |
| {teammate-2} | {custom or built-in} | {role} | {skill} | {output-file} |

## Procedure

### Step 0: Check Existing Workspace
Check `_workspace/` to distinguish fresh runs, partial revisions (pass prior artifact paths to agents), or new-input runs.

### Step 1: Prepare
Analyze inputs and store normalized inputs under `_workspace/00_input/`.

### Step 2: Spawn Agents & Register Tasks
1. Spawn named agents in parallel in a single message:
   - `Agent(name: "{teammate-1}", subagent_type: "{type}", prompt: "...")`
   - `Agent(name: "{teammate-2}", subagent_type: "{type}", prompt: "...")`
2. Register shared tasks with dependencies (`3–6` tasks per teammate):
   - `TaskCreate({ title: "{task-1}", assignee: "{teammate-1}" })`
   - `TaskCreate({ title: "{task-2}", depends_on: ["{task-1}"] })`

### Step 3: Coordinate Collaboration
- Track status via `TaskList` and completion notifications.
- Route reviews via `SendMessage({ to: "{teammate-2}" }, "Review _workspace/01_... and list issues")`, then forward feedback to `{teammate-1}` for targeted edits.
- Write every intermediate deliverable to `_workspace/{phase}_{teammate}_{artifact}.md`.

### Step 4: Freeze Stage Artifacts
Because named agents stay reachable across turns, prevent silent drift at stage boundaries:
1. Confirm via `TaskList` and notifications that all phase producers completed.
2. Send a freeze notice via `SendMessage`: *"Phase {X} artifacts are frozen. Write any later fixes to `*_v2.md` and notify the leader rather than editing the frozen file."*
3. Record hashes: `shasum _workspace/{phase}_* > _workspace/freeze_{phase}.sha`.
4. Pass both artifact paths and the freeze hash file to downstream agents.

### Step 5: Integrate
1. Confirm all tasks finished in `TaskList`.
2. Verify frozen hashes (`shasum -c _workspace/freeze_{phase}.sha`) before synthesizing; if modified, check what changed and re-run affected downstream checks.
3. Write final deliverable to `{output-path}/{filename}`.

### Step 6: Wrap Up
Keep `_workspace/` for auditability and summarize results for the user. Use `TaskStop` only if a background worker must be halted manually.

## Error Handling

| Failure | Action |
|---|---|
| Unresponsive teammate | Ping via `SendMessage`; if still unresponsive, spawn a fresh agent of the same `subagent_type` under a new name with prior artifact paths. |
| Quota / auth / permission failure | Do not retry. Inspect partial artifacts directly, log gaps in `_workspace/`, and report verified state to the user. |
| > 50% agents fail | Pause and ask the user whether to continue. |
| Timeout | Synthesize completed portions and list unfinished scope explicitly. |
| Conflicting data | Keep both entries side-by-side with sources. |
| Stale task status | Verify via `TaskList` and update directly with `TaskUpdate`. |

## Test Scenarios

### Happy Path
1. Spawn {N} named teammates and register {M} dependent tasks.
2. Run {K} review cycles, freeze artifacts, and integrate into `{output-path}/{filename}`.

### Error Path
1. `{teammate-2}` stalls in Step 3.
2. Nudge once via `SendMessage`, then replace with `{teammate-2}b` passing `_workspace/` paths; report partial rework.
```

---

## Template C: Sub-agent Delegation

```markdown
---
name: {domain}-orchestrator
description: "Delegates independent {domain} tasks to parallel sub-agents. Use for {initial triggers} and follow-ups (revise, re-run, update, refine)."
---

## Execution Mode: Sub-agent Delegation

### Step 0: Check Existing Workspace
Inspect `_workspace/` for fresh vs. partial vs. new-input runs.

### Step 1: Prepare
Analyze inputs and initialize `_workspace/`.

### Step 2: Parallel Dispatch
Invoke `Agent` (no `name`) in parallel in a single message:

| Agent | `subagent_type` | Input | Output |
|---|---|---|---|
| {agent-1} | {type} | {source} | `_workspace/{phase}_{agent}_{artifact}.md` |
| {agent-2} | {type} | {source} | `_workspace/{phase}_{agent}_{artifact}.md` |

Wait for completion notifications; do not duplicate delegated searches in the main thread.

### Step 3: Aggregate & Wrap Up
Merge return values and `_workspace/` outputs into the final deliverable, keep `_workspace/`, and summarize.

## Error Handling
- Retry transient failures once; if still failing, disclose the gap and proceed.
- Never retry quota, auth, or permission failures; report verified partial progress.
- Pause and ask the user if more than half of the sub-agents fail.
```

---

## Hybrid Mode & Authoring Rules

Label each phase with its mode and document boundary handoffs explicitly:

```markdown
## Execution Mode: Hybrid

| Phase | Mode | Rationale |
|---|---|---|
| 1 (Scope) | Main agent / Sub-agent | Confirm target items upfront |
| 2 (Bulk audit) | Workflow orchestration | Enumerable items + adversarial checks |
| 3 (Reconcile) | Persistent collaboration | Resolve conflicting findings interactively |
| 4 (Final QA) | Sub-agent delegation | Independent single-pass sign-off |
```

- **Workflow -> Persistent:** Persist Workflow JSON into `_workspace/` and pass file paths to persistent agents.
- **Persistent -> Workflow:** Freeze persistent outputs (Step 4) before passing their paths into `args` for a `Workflow` script.
- Always include follow-up trigger words (`re-run`, `update`, `revise`, `refine`, `improve previous`) in `description` so the orchestrator fires on second-pass requests too.
