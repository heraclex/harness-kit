# Execution Modes — The Three Modes of Harness v2

This guide explains the capabilities, constraints, and selection criteria for the three execution modes in Harness v2, supplementing Phase 2-1 of `SKILL.md`.

---

## Contents

1. [Mode A: Workflow Orchestration](#1-mode-a-workflow-orchestration)
2. [Mode B: Persistent Agent Collaboration](#2-mode-b-persistent-agent-collaboration)
3. [Mode C: Sub-agent Delegation](#3-mode-c-sub-agent-delegation)
4. [Decision Tree](#4-decision-tree)
5. [Migrating from v1 to v2](#5-migrating-from-v1-to-v2)

---

## 1. Mode A: Workflow Orchestration

Run an orchestration script via the `Workflow` tool. Control flow (fan-out, loops, conditional branching) is defined **in code** rather than improvised turn-by-turn by the model, making execution reproducible and well suited to large-scale parallel runs.

```text
[Main Agent] → Workflow(script)
           ├── phase('collect'): pipeline(items, item => agent(...))
           ├── phase('verify'):  adversarial verification per finding (parallel)
           └── return { confirmed }   ← structured final result
```

**Key Primitives:**
- `agent(prompt, opts)` — Runs a sub-agent. Passing a JSON Schema in `opts.schema` returns a validated object (auto-retrying on schema mismatch without brittle parsing). Use `opts.agentType` to target custom agents in `.claude/agents/`, `opts.effort` to adjust reasoning depth, and `opts.isolation: 'worktree'` to isolate concurrent file edits.
- `pipeline(items, stage1, stage2, ...)` — Streams each item independently through multiple stages with no cross-item barrier. **Use as the default for multi-stage flows.**
- `parallel(thunks)` — Synchronization barrier that waits for all thunks to settle. Use only when the next stage needs **every** prior result (e.g., deduplication, early stop on zero total findings).
- `phase(title)` / `log(msg)` — Groups progress updates and reports status cleanly.
- `budget` — Connects to user-supplied token budgets (e.g., `+500k`). Read `budget.total` and `budget.remaining()` to scale loop bounds dynamically.
- `workflow(nameOrRef, args)` — Nests another workflow up to one level deep for hierarchical delegation.

**Characteristics:**
- Deterministic, repeatable control flow.
- Type-safe JSON handoffs via `schema`.
- Supports `resumeFromRunId` to resume interrupted runs while reusing cached results for unchanged `agent()` calls.
- Runs in the background and notifies on completion.

**Constraints:**
- **Requires user consent:** Only use when the user explicitly asked for workflow execution or invoked a generated orchestrator skill that specifies `Workflow`. Keep default agent counts small and scale up only when asked for exhaustive sweeps.
- Scripts must be **pure JavaScript** (no TypeScript syntax). Never call `Date.now()`, `Math.random()`, or zero-arg `new Date()`, as non-determinism breaks replay/resume; pass timestamps via `args`.
- `meta` must contain **literals only** (no variables, function calls, or spread syntax).
- Sessions enforce per-session concurrency limits (excess calls queue automatically) and per-workflow total call caps.
- Failed or skipped `agent()` calls return `null`, and `parallel()` does not throw—always apply `.filter(Boolean)`.
- `parallel()` only synchronizes completion, not subsequent edits. At mode boundaries in hybrid orchestrators, freeze artifacts before waking persistent agents with `SendMessage` (`orchestrator-template.md`, Template B Step 4).

**Best for:** Enumerable N-file or M-angle fan-outs, loop-until-dry + adversarial verification, large migrations/audits, and structured reporting.

**Avoid when:** Targets emerge dynamically through open-ended dialogue or frequent human mid-run decisions are required.

> See `workflow-recipes.md` for copy-ready script skeletons and common pitfalls.

## 2. Mode B: Persistent Agent Collaboration

Spawn named agents and coordinate them via `SendMessage` and a shared task list. This replaces legacy v1 "Agent Teams".

**Key difference from v1:** `TeamCreate` and `TeamDelete` no longer exist. No explicit team object is created—any named agents spawned in the session automatically belong to one implicit collaboration group.

```text
[Main Agent (Leader)]
    ├── Agent(name: "researcher", subagent_type: "...", prompt: ...)   ← parallel spawn
    ├── Agent(name: "critic", ...)
    ├── TaskCreate(task + dependencies) → shared task list
    ├── SendMessage({to: "researcher"}, ...)  ← follow-up keeping prior context
    └── Receive completion notifications → aggregate → final summary
```

**Key Primitives:**
- `Agent(name: ..., subagent_type: ..., model: ..., prompt: ...)` — Setting `name` creates a persistent agent reachable via `SendMessage`. Runs in background by default (`run_in_background: false` to block).
- `SendMessage({to: name})` — Continues an existing agent **with its prior context intact**, enabling targeted follow-ups ("revise only section 2 of your draft").
- `TaskCreate` / `TaskUpdate` / `TaskList` / `TaskGet` — Shared task list for progress tracking, dependencies, and supervisor dispatch.
- `TaskStop` — Terminates runaway or unneeded background workers.

**Constraints:**
- Coordination converges on the leader; keep persistent teams to **3–5 agents**.
- Keep delegation depth to **at most 2 hops** to avoid latency and context dilution.
- Higher token cost than one-shot sub-agents.
- Named agents remain reachable after reporting completion; freeze output files at stage boundaries before downstream consumers read them.

**Best for:** Producer–reviewer negotiation loops, resolving conflicting findings across domains, dynamic supervisor re-assignment, and long-lived session specialists.

## 3. Mode C: Sub-agent Delegation

Invoke `Agent` without `name` for one-shot work. Results return directly to the main agent with no inter-agent messaging or persistent state.

```text
[Main Agent] → Agent(subA) ─┐
             → Agent(subB) ─┼→ (parallel, background by default) → notify → synthesize
             → Agent(subC) ─┘
```

**Characteristics & Constraints:**
- Fast and lightweight; main agent receives concise summaries.
- Batch independent `Agent` calls in one message for parallel execution.
- No follow-up `SendMessage` and no retained context once finished.

**Best for:** One-off lookups, independent specialist reviews, or single-pass verification.

## 4. Decision Tree

```text
Can worklist, verification criteria, and loop bounds be expressed in code upfront?
├── Yes → Mode A: Workflow Orchestration
│         (Requires user consent/orchestrator trigger; keep default fan-out lean)
│
└── No  → Does quality depend on iterative dialogue and retained agent context?
          ├── Yes → Mode B: Persistent Agent Collaboration
          │
          └── No  → Two or more agents needed?
                    ├── Yes → Mode C: Parallel Sub-agent Delegation
                    └── No  → Mode C: Single Sub-agent Delegation
```

**Common Hybrid Patterns:**
| Combination | Flow | Example |
|---|---|---|
| Workflow collect -> Persistent synthesis | A -> B | Fan out large research sweep, then have persistent specialists reconcile contradictions |
| Persistent draft -> Workflow verify | B -> A | Team drafts proposal, then Workflow runs parallel adversarial fact-checking |
| Sub-agent scout -> Workflow run | C -> A | Scout discovers target files/items and passes `args.items` into Workflow |

## 5. Migrating from v1 to v2

When auditing an existing harness, replace v1 patterns according to this table:

| v1 Element | Status | v2 Replacement |
|---|---|---|
| `TeamCreate(team_name, members)` | **Removed** | Spawn parallel `Agent(name: ...)` calls in one message |
| `TeamDelete` / "Team cleanup" step | **Removed** | Delete step (agents finish naturally; use `TaskStop` if needed) |
| "One active team per session" limit | **Obsolete** | Implicit session group removes this constraint |
| `SendMessage({to: "all"})` | **Changed** | Send targeted `SendMessage` calls only to relevant peers |
| `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` | **Unnecessary** | Remove all references from docs and scripts |
| Blanket `model: "opus"` | **Deprecated** | Choose `fable` / `opus` / `sonnet` per task (`model-selection-guide.md`) |
| Team-simulated large fan-outs | **Upgraded** | Convert to `Workflow` script with `pipeline()` + `schema` + resume |
| Phase 0 `_workspace/` check | **Keep** | Keep and add `resumeFromRunId` for Workflow mode |
| `_workspace/` naming & `CLAUDE.md` pointer | **Keep** | Keep unchanged |
