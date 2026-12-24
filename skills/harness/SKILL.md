---
name: harness
description: "Design a project-specific agent harness for Claude Code or VS Code GitHub Copilot: define specialized agents, handoffs, and modular skills. Use when the user asks to 'build a harness', 'design a harness', 'set up harness engineering', 'create an agent team', or 'architect an agent workflow', as well as when extending, auditing, inspecting, or syncing an existing harness ('audit the harness', 'check harness status', 'sync agents and skills'). For retrospectives and reflecting execution feedback into an existing harness, use the harness-kit:evolve skill."
---

# Harness Kit — Agent Team & Skill Architecture

Design a harness tailored to the target project. Define each agent's role and generate the modular skills they follow.

## Core Principles

1. Put agent definitions in `project/.claude/agents/` (Claude Code) or `project/.github/agents/*.agent.md` (VS Code GitHub Copilot), and skills in `project/.claude/skills/`, `project/.github/skills/`, or shared `project/.agents/skills/`. Agent files define *who* does the work; skill files define *how* the work is done.
2. Choose the execution mode from the shape of the control flow. On Claude Code: use **Workflow orchestration** when step order and loop conditions are expressible in code, **Persistent agent collaboration** when specialists exchange feedback with retained context, or **Sub-agent delegation** for one-shot tasks. On VS Code GitHub Copilot, compile orchestration into **subagents + `handoffs:` + `_workspace/` artifacts** per `references/vscode-copilot-adapter.md`.
3. Choose each agent's model based on task complexity, horizon, autonomy, and latency (`fable` / `opus` / `sonnet` on Claude Code; omit `model:` or use explicit Copilot models on VS Code). See Phase 3 and `references/vscode-copilot-adapter.md` for full rules.
4. Keep `CLAUDE.md` (and/or `.github/copilot-instructions.md`) minimal: record only the orchestrator trigger rule and change history so future sessions can discover the harness without bloating context.
5. Continuously feed lessons from real runs back into agents, skills, and trigger pointers. Use `harness-kit:evolve` to capture execution deltas and generalize feedback.
6. Write generated agent definitions, skills, orchestrators, and pointer entries in English by default, or in the language the user explicitly requests (and match the existing file language when extending an existing harness).

## Workflow

### Phase 0: Audit Existing Harness

Whenever this skill triggers, inspect the current workspace first:

1. Detect existing runtime surfaces: check `project/.claude/` (`CLAUDE.md`) and `project/.github/agents/`, `project/.github/skills/`, `project/.agents/skills/`, `project/.github/copilot-instructions.md` (if present). Determine target runtime: `claude-code`, `vscode-copilot`, or `both` (ask if unclear).
2. Route based on the current state:
   - **New build:** If target agent or skill directories are missing or empty, run Phases 1 through 6.
   - **Extend existing harness:** If adding or modifying agents/skills in an existing harness, run only the required phases from the matrix below:

   | Change | Phase 1 | Phase 2 | Phase 3 | Phase 4 | Phase 5 | Phase 6 |
   |---|---|---|---|---|---|---|
   | Add agent | Skip (use Phase 0) | Decide mode, team, and step only | Required | If dedicated skill needed | Update orchestrator | Required |
   | Add/edit skill | Skip | Skip | Skip | Required | If wiring changes | Required |
   | Change architecture/mode | Skip | Required | Affected agents only | Affected skills only | Required | Required |

   - **Operate / maintain:** If auditing, fixing, or syncing an existing harness, jump to Phase 7.
3. Cross-check the actual agent and skill files against `CLAUDE.md` and/or `.github/copilot-instructions.md` to spot drift or mismatches.
4. Present your audit summary, target runtime(s), and execution plan to the user and confirm before generating files.

### Phase 1: Domain & Control-Flow Analysis

1. Clarify the project's domain, goal, and deliverables from the user's request.
2. Break the work into task types (generation, verification, editing, analysis, integration).
3. Inspect the control-flow shape to guide execution-mode selection:
   - Can work items be enumerated upfront (e.g., N files to migrate or M perspectives to audit)?
   - Does the task require an iterative generate-verify-fix loop?
   - Do agents need to exchange feedback or negotiate across turns?
   - Must the user converse with the same specialist across turns in one session?
4. Check for overlaps or conflicts with existing agents and skills found in Phase 0.
5. Inspect the codebase to identify the tech stack, data models, key modules, and existing verification commands.
6. Match your explanation depth to the user—avoid unexplained jargon when presenting proposals to non-technical stakeholders.
7. For long-running or repeated delivery, propose the opt-in `references/evolution-loop.md` contract. Agree on the done command, budget, permissions and human stops; ordinary one-shot teams need no ledger.
8. For a **Milestone Delivery** request, use the [preset and worker contract](references/worker-contract.md). Propose any requested runtime guardrails as a diff only; never install hooks or edit project settings.

### Phase 2: Execution Mode & Team Architecture Design

#### 2-1. Choose Execution Mode

`harness-kit` targets Claude Code's three native multi-agent primitives. Select the mode per phase:

| Execution Mode | Primitives | Best For |
|---|---|---|
| **Workflow orchestration** | `Workflow` script (`agent()`, `pipeline()`, `parallel()`, `phase()`) | Worklists, verification criteria, and loop conditions expressible in code; schema-validated outputs; tens to hundreds of calls |
| **Persistent agent collaboration** | `Agent(name:)`, `SendMessage`, `TaskCreate`, `TaskUpdate` | Named specialists retaining conversation context across iterative feedback, negotiation, or co-editing |
| **Sub-agent delegation** | One-shot `Agent` calls (background by default, parallelizable) | Fire-and-forget independent tasks where no inter-agent dialogue is needed |

Decision order:

1. If the worklist, verification rules, and iteration bounds can be expressed deterministically in code, pick **Workflow orchestration** so execution is reproducible rather than left to ad-hoc model routing.
2. Otherwise, if agents must debate, share evolving state, or retain context across turns, pick **Persistent agent collaboration**.
3. Otherwise, pick **Sub-agent delegation**.
4. When phases have different needs, use a **hybrid mode** and label each step with `**Execution mode:**` in the orchestrator.

Using the `Workflow` tool requires user consent: either the user asked for workflow execution directly, or they invoked a generated orchestrator skill that declares `Workflow` usage. Keep default fan-outs small (a few agents) and only scale to exhaustive/broad sweeps when the user explicitly requests thoroughness.

> When targeting **VS Code GitHub Copilot** (or `both`), map Mode A/B/C onto subagents + `handoffs:` + `_workspace/` per `references/vscode-copilot-adapter.md`.
> See `references/execution-modes.md` for Claude Code concurrency caps, JSON schemas, token budgets, and resume behavior.

#### 2-2. Choose Team Pattern & Quality Patterns

1. Split work by domain specialty.
2. Select from the six core architecture patterns (details in `references/team-patterns.md`):
   - **Pipeline:** Sequential stages where each output feeds the next. Fits `pipeline()`.
   - **Fan-out / Fan-in:** Parallel independent work merged at the end. Fits `pipeline()` (use `parallel()` only when a full barrier is required).
   - **Expert Pool:** Route each input to the right specialist only. Fits sub-agents or persistent agents.
   - **Producer–Reviewer:** One agent creates, another verifies and sends feedback. Fits Workflow adversarial checks or a persistent pair.
   - **Supervisor:** Central coordinator dynamically assigns and re-balances work based on progress. Fits persistent agents + shared tasks.
   - **Hierarchical Delegation:** Parent delegates to sub-coordinators. Keep depth to at most 2 levels (and max 1 nested `workflow()` call).
3. Layer workflow-native quality patterns whenever accuracy is critical:
   - **Adversarial verification:** Attach N independent verifiers per finding; keep only findings ruled `confirmed` by majority vote (never treat `refuted` or `uncertain` as passing).
   - **Judge panel:** Generate N independent drafts, score blindly in parallel, and synthesize the final result from the top-ranked draft plus strengths of runners-up.
   - **Loop-until-dry:** Repeat search passes until K consecutive passes yield 0 unseen findings (deduplicate against a `seen` set, not just `confirmed`).
   - **Multi-angle sweep:** Search in parallel across orthogonal axes (container, content, entities, timeline).
   - **Completeness critic:** Run a final reviewer tasked solely with identifying missed axes, unverified claims, or unread sources.

#### 2-3. Agent Splitting Criteria

Split or merge agents based on specialty overlap, parallelizability, context load, and cross-team reuse. See the decision table in `references/team-patterns.md` ("Agent Splitting Criteria").

### Phase 3: Write Agent Definitions

Define reusable specialists in `project/.claude/agents/{name}.md`. Do not inline reusable role prompts only inside `Agent` calls.

- Saved files let any session invoke `subagent_type: "{name}"` or `agentType: "{name}"`.
- Define clear input/output contracts upfront so handoffs remain stable.
- Keep *who* (identity, principles, I/O rules) in the agent file and *how* (step-by-step procedures) in skills.
- Do not create custom agent files for trivial one-off tasks that built-in `general-purpose`, `Explore`, or `Plan` agents already cover.

#### Check for Overlap First

Before creating a new agent file, inspect `project/.claude/agents/` for overlapping roles (even when adding a single agent). Reuse or generalize an existing agent instead of duplicating roles under new names, unless deliberate domain specialization is required. See `references/team-patterns.md` ("Agent Reuse Design").

#### Model Selection Policy

Assign models per agent based on complexity, duration, autonomy, and speed—using YAML frontmatter `model:` or call-site `model` / `opts.model`—and document the rationale in a comment:

| Model | Selection Criteria | Typical Tasks |
|---|---|---|
| `fable` | Highest-difficulty work requiring autonomous multi-step planning over long horizons | Orchestration, long-horizon strategy/execution, massive synthesis, ambiguous problem scoping |
| `opus` | Scoped but deep reasoning, analysis, and complex implementation | Architecture/design, non-trivial code generation, deep debugging, cross-verification, creative writing |
| `sonnet` | Well-defined procedures where speed and cost efficiency matter | Log parsing, format conversion, static checks, routine collection, standard summaries |
| `haiku` | Narrow, low-risk work where speed and cost dominate | Formatting, mechanical checks, triage and routine QA (not sole correctness review) |

- Default to `sonnet` when unsure.
- Never blanket-pin every agent to `fable` or `opus` solely because a role sounds important.
- Keep coordinator and worker tiers independent: a `fable` coordinator can still dispatch `sonnet` collectors and `opus` verifiers.
- See `references/model-selection-guide.md` for detailed rules.

#### Agent File Structure

- Frontmatter requires `name` and `description`. Add `tools` to restrict capabilities when appropriate (omit `Edit`/`Write` on read-only reviewers).
- For agents that modify existing files, always include **both** `Write` and `Edit` so the agent does not avoid editing large files or fall back to creating duplicate files.
- For persistent agents, include a `## Communication Rules` section specifying `SendMessage` peers, shared task usage, and reporting available tools on first check-in (since lazy-loaded tools such as `TaskCreate`/`TaskUpdate` can vary by environment).
- Include core role, working principles (with reasoning), I/O rules, re-invocation behavior, error handling, and collaboration links. See `references/team-patterns.md` ("Agent Definition Structure").

#### QA Agent Rules

- Give QA agents full inspection and execution tools (`Explore` is read-only and cannot run verification scripts).
- Verify integration contracts end-to-end (e.g., API payload vs. consumer types/hooks), not just file existence.
- Run QA incrementally as modules finish rather than deferring everything to the end.
- Follow `references/qa-agent-guide.md`.
- For projects with a runnable app, generate a `verify-<app>` skill from `references/verify-app-template.md`.

### Phase 4: Generate Skills

Create each agent's workflow skills in `project/.claude/skills/{name}/SKILL.md` following `references/skill-writing-guide.md`.

#### 4-0. Check for Overlap First

Inspect `project/.claude/skills/` before creating a new skill. Reuse, extend, or generalize existing skills whenever possible instead of spawning near-duplicates.

#### 4-1. Directory Layout

```text
skill-name/
├── SKILL.md              # Required: YAML frontmatter (name, description) + Markdown body
├── scripts/              # Optional: deterministic executable helpers
├── references/           # Optional: detailed docs loaded on demand
└── assets/               # Optional: templates, schemas, or static assets
```

#### 4-2. Write Trigger-Ready Descriptions

Claude routes skills using `name` and `description`. State what the skill does, specific situations/keywords that trigger it, and boundary exclusions so it does not misfire.

- **Weak:** `"Processes PDF documents."`
- **Strong:** `"Read PDFs, extract text/tables, merge, split, rotate, watermark, encrypt, or OCR documents. Use whenever the user mentions .pdf files or requests PDF output transformations."`

#### 4-3. Authoring Principles

| Principle | Practice |
|---|---|
| **Explain why** | Pair rules with their rationale instead of bare `ALWAYS`/`NEVER` commands so agents handle edge cases properly. |
| **Keep it concise** | Keep `SKILL.md` under 500 lines; move deep material to `references/`. |
| **Generalize** | Write reusable principles rather than overfitting to one example. |
| **Bundle repeated scripts** | If multiple runs rewrite the same helper script, put it in `scripts/`. |
| **Use imperative voice** | Write clear, direct action steps for agents. |

#### 4-4. Progressive Disclosure

| Layer | Loaded When | Target Size |
|---|---|---|
| Metadata (`name`, `description`) | Always in catalog | ~100 words |
| `SKILL.md` body | When skill is invoked | < 500 lines |
| `references/` | Only when relevant | Unbounded (add TOC if > 300 lines) |
| `scripts/` | Executed directly as needed | Unbounded |

#### 4-5. Wire Agents and Skills

- One agent can use multiple skills; multiple agents can share one skill.
- Skills hold *how*; agents hold *who*.

### Phase 5: Integrate & Build the Orchestrator

The orchestrator is itself a skill that coordinates agents, skills, handoffs, and error recovery. Use `references/orchestrator-template.md` and `references/workflow-recipes.md`.

When extending an existing harness, update the existing orchestrator instead of creating a parallel one, and update its `description` with any new trigger keywords.

#### 5-0. Orchestrator Modes

- **A. Workflow orchestration:** Define `meta`, `phase()`, `pipeline()`, `parallel()`, and `agent(..., {schema})` inside the orchestrator skill.
- **B. Persistent agent collaboration:** Spawn parallel named agents (`Agent(name:)`), track dependencies via `TaskCreate`/`TaskUpdate`, coordinate via `SendMessage`, and freeze artifacts at stage boundaries.
- **C. Sub-agent delegation:** Dispatch N parallel `Agent` calls in one message and aggregate results.
- **Hybrid:** Mix modes per phase and label each phase's mode explicitly.

#### 5-1. Data-Passing Protocols

| Method | Mechanism | Best Mode | When to Use |
|---|---|---|---|
| **Structured return** | `Workflow` `agent(prompt, {schema})` | Workflow | Downstream code consumes typed JSON |
| **Return message** | `Agent` tool response | Sub-agent | Main agent synthesizes brief summaries |
| **Direct message** | `SendMessage` | Persistent | Live negotiation and targeted revisions |
| **Shared task list** | `TaskCreate` / `TaskUpdate` | Persistent | Dependency tracking and dynamic dispatch |
| **Files** | `_workspace/{phase}_{agent}_{artifact}.{ext}` | Any | Large payloads, auditability, or re-runs |

File conventions:
- Store intermediate artifacts under `_workspace/`.
- Name files `{phase}_{agent}_{artifact}.{ext}` (e.g., `01_analyst_requirements.md`).
- Write only final deliverables to the user's target path; retain `_workspace/` for auditing and partial re-runs.

#### 5-2. Error Handling

- Retry transient failures once; if still failing, proceed without that item and explicitly log the omission in the final report. Never drop conflicting data silently—preserve both with provenance.
- **Do not retry non-recoverable failures** (usage quota exhausted, expired auth, permission denied). Inspect partial outputs directly, record gaps in `_workspace/`, and report verified progress (and quota reset time if applicable) without guessing or fabricating unverified agent judgments.
- In `Workflow` scripts, failed/skipped `agent()` calls return `null` and `parallel()` does not throw—always apply `.filter(Boolean)` and `log()` skipped counts.
- For stalled persistent agents, nudge once via `SendMessage`; if still unresponsive, spawn a fresh instance of the same `subagent_type` with a new name and pass prior context paths.

#### 5-3. Scale & Token Budgets

| Scale | Persistent Agents | Workflow `Agent` Calls |
|---|---|---|
| Small (< 10 items) | 2–3 | 2–5 |
| Medium (10–20 items) | 3–5 | ~10 (auto-queued beyond concurrency cap) |
| Large (> 20 items) | Supervisor + 3–5 workers | Tens to hundreds (cap: 1,000) |

Keep default scale lean. If the user supplies a token budget (e.g., `+500k`), scale iterations using `budget.total` and `budget.remaining()`.

#### 5-4. Register Minimal Pointer (`CLAUDE.md` / `.github/copilot-instructions.md`)

Append only the trigger pointer and change-history table to `project/CLAUDE.md` (Claude Code) and/or `project/.github/copilot-instructions.md` (VS Code Copilot):

````markdown
## Harness: {Domain Name}

**Goal:** {One-line summary of the harness goal}

**Trigger:** Use the `{orchestrator-skill-name}` skill for requests involving {domain}. Simple standalone questions may be answered directly.

**Change History:**
| Date | Change | Target | Reason |
|---|---|---|---|
| {YYYY-MM-DD} | Initial setup with harness-kit | All | - |
````

Do **not** duplicate agent lists, skill lists, directory trees, or detailed instructions inside `CLAUDE.md`.

#### 5-5. Support Follow-Up & Partial Re-runs

Include follow-up triggers (`re-run`, `update`, `revise`, `refine`, `fix part of`, `improve previous`) in the orchestrator's `description`, and check `_workspace/` (and `run_meta.json` `resumeFromRunId` in Workflow mode) in Step 0 so follow-up prompts update only the affected step instead of restarting from scratch.

#### 5-6. Long-running teams (when approved)

Apply `references/evolution-loop.md` to the chosen template. Have the lead own the shared ledger and execute checks outside Workflow scripts. Wire `status` and role `brief` into dispatch, class-based `fail` routing into retries and `finish` into sign-off. Freeze scope with `plan`, gate completion on `next`, pass `--role` to `start`/`fail`, and log forks with `decisions.py`. Preserve stricter project limits. Required failures or missing evidence override any partial-success fallback.

For an opt-in [end-of-run audit](references/run-audit.md), `preflight` the approved plan before dispatch and require the canonical QA report before each `finish`. If using the supervised clock, pass the active session ID on writes and stop it with a handoff note before transfer or review. Give a fresh read-only reviewer the local export and originals. Require both `next.worklist_complete` and a current certified audit; only the lead appends corrections.

Only when the owner opts in to unattended delivery, follow `references/wake-up-runner.md`: start with `runner.py observe`, write a task brief per item, then set `"mode": "dispatch"`. The runner is the lead for its session and never resumes stopped work.

For several epics, follow `references/program-runner.md` instead, and only with the owner's opt-in. The owner commits the acceptance commands and freezes the roadmap. `program.py wake` then plans each epic just in time and runs it through the runner. It verifies epics `1..N`, certifies each epic with the audit and an independent reviewer, and opens one pull request per epic. With the optional `review_rounds: N`, a rejected review runs up to `N` fix workers, and each new revision is verified, audited and reviewed again. It merges only `auto` epics and never pushes the base branch.

### Phase 6: Verification & Testing

Follow `references/skill-testing-guide.md`:

1. **Structural & reference checks:** Verify agent paths, `SKILL.md` frontmatter (`name`, `description`), matching `subagent_type`/`agentType` names, and avoid `.claude/commands/` clutter.
2. **Mode-specific checks:**
   - Workflow: `meta` uses literals only; no `Date.now()`/`Math.random()`; `.filter(Boolean)` present; `parallel()` used only when a full barrier is needed; `phase()` titles match `meta.phases`.
   - Persistent: verify `SendMessage` paths, task dependencies, agent count, and boundary artifact freezing.
   - Sub-agent: verify I/O wiring and batched parallel calls.
   - Hybrid: verify each phase states its mode and handoffs do not drop data.
3. **Execution & A/B testing:** Run 2–3 realistic prompts (with-skill vs. baseline, optionally automated via the Workflow A/B recipe in `references/skill-testing-guide.md`) and score with objective assertions + user review. Generalize fixes instead of overfitting.
4. **Trigger boundary checks:** Test 10 `should-trigger` prompts and 10 near-miss `should-NOT-trigger` boundary prompts, checking for collisions with existing skills.
5. **Dry-run trace:** Trace step ordering, data flow, and failure fallbacks end-to-end.
6. **Document test scenarios:** Include at least one happy-path and one failure-path scenario under `## Test Scenarios` in the orchestrator skill.
7. **If the evidence loop is enabled:** In a disposable workspace, replay reworded findings, interrupt and resume, reject a failing completion gate, and prove a promoted check on both bad and fixed fixtures. Verify the next brief drops the replaced rule.
8. **For a requested M1 comparison:** Follow [blind evaluation](references/evaluation-loop.md). Preview the frozen instruction snapshots and call budget first. Only the lead runs the approved CLI outside Workflow scripts. Report the recommendation without changing live instructions. For a skill used with tools, run the [worktree evaluation](references/evaluation-loop.md#4-tool-using-tasks-worktree-evaluations-m1c) with a negative control and a deliberately broken candidate first.

### Phase 7: Operations, Maintenance & Evolution

- Use **`harness-kit:evolve`** when the user asks to reflect on a run, incorporate feedback, or evolve an existing harness (`"evolve the harness"`, `"reflect on this run"`).
- For direct maintenance (`"audit the harness"`, `"sync agents and skills"`):
  1. Compare `.claude/agents/`, `.claude/skills/`, orchestrators, and `CLAUDE.md` to list mismatches.
  2. Apply one incremental change at a time and re-verify immediately.
  3. Record every change in the `CLAUDE.md` Change History table.
  4. Re-run structural, trigger, and dry-run checks before finishing.
- At a milestone boundary of an evidence-loop project, run `scripts/mining.py history` and `table --check` before proposing changes ([mining](references/evolution-loop.md#mine-before-choosing-m4)). Mine transcripts only with the owner's explicit opt-in, and triage proposals before presenting them.
- Proactively suggest `harness-kit:evolve` whenever similar feedback repeats twice, an agent fails repeatedly for the same reason, or users keep bypassing the orchestrator manually.

## Deliverable Checklist

- [ ] Reusable custom agents placed in `project/.claude/agents/` (one-off tasks use built-in types).
- [ ] Skills (`SKILL.md` < 500 lines) and `references/` placed in `project/.claude/skills/`.
- [ ] Single orchestrator skill defines execution mode(s), data-passing protocol, error handling, Step 0 re-run handling, and test scenarios.
- [ ] Per-agent `model:` chosen by task criteria with rationale comments (no blanket pinning).
- [ ] Workflow scripts pass `.filter(Boolean)`, use literal `meta`, and avoid `parallel()` where `pipeline()` works.
- [ ] No overlapping duplicate agents or skills created without checking existing ones first.
- [ ] Skill `description` includes trigger conditions and follow-up keywords, verified with should-trigger and near-miss cases.
- [ ] `CLAUDE.md` contains only the minimal trigger pointer and change history.

## Reference Guides

- **Execution modes:** `references/execution-modes.md`
- **Model selection guide:** `references/model-selection-guide.md`
- **Team patterns, quality patterns & agent definitions:** `references/team-patterns.md`
- **Real-world team examples:** `references/team-examples.md`
- **Workflow script recipes & pitfalls:** `references/workflow-recipes.md`
- **Orchestrator templates:** `references/orchestrator-template.md`
- **Long-running feedback and evolution:** `references/evolution-loop.md`
- **Unattended wake-up runner (opt-in):** `references/wake-up-runner.md`
- **Multi-epic program runner (opt-in):** `references/program-runner.md`
- **Skill authoring guide:** `references/skill-writing-guide.md`
- **Skill testing & A/B evaluation guide:** `references/skill-testing-guide.md`
- **M1 blind instruction comparisons and M1c worktree evaluations:** `references/evaluation-loop.md`
- **QA agent design guide:** `references/qa-agent-guide.md`
- **VS Code GitHub Copilot adapter:** `references/vscode-copilot-adapter.md`
