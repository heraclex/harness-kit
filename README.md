# harness-kit

<p>
  <img src="https://img.shields.io/badge/Version-0.5.0-brightgreen.svg" alt="Version">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License"></a>
  <img src="https://img.shields.io/badge/Claude_Code-Plugin-purple.svg" alt="Claude Code Plugin">
  <img src="https://img.shields.io/badge/VS_Code-Copilot-007ACC.svg" alt="VS Code Copilot">
  <img src="https://img.shields.io/badge/Execution_Modes-3-teal.svg" alt="3 Execution Modes">
  <img src="https://img.shields.io/badge/Patterns-6+Quality-orange.svg" alt="Patterns">
</p>

**harness-kit builds agent teams for Claude Code and VS Code GitHub Copilot.** Ask it to
“build a harness for this project.” It audits the project, proposes a team for approval,
then generates the agents, skills, handoffs and orchestrator.

[Quickstart](docs/quickstart.md) · [Prompt template (v2)](prompt_v2.template.md) · [Install](#install) · [Adoption plan](PLAN_V1.md)

## How the agent team works

For a long-running project, opt into the [evidence loop](skills/harness/references/evolution-loop.md).
Start in the middle row. The team fixes failures above it and improves the next run below it.

![Team process: build, review and verify each item. Route failures to bounded retries or human escalation. At milestone review, replace reminders with proven checks.](docs/agent-team-process.svg)

The lead groups failures by what broke, even when two reviewers describe it differently.
Stricter project limits always win. A checkpoint preserves progress, but a person or an
approved runner must start the next session.

## Core Features

- **Dual-runtime architecture.** Generates native `.claude/agents/` + `.claude/skills/` for Claude Code, `.github/agents/*.agent.md` + `.github/skills/` + `handoffs:` for VS Code GitHub Copilot, or shared dual-target layouts (`both`).
- **Modular skills & references.** Clean `harness` and `evolve` skills backed by structured reference guides (including [vscode-copilot-adapter.md](skills/harness/references/vscode-copilot-adapter.md)).
- **Three native Claude Code execution modes:**
  1. **Workflow orchestration** — deterministic JS scripts (`pipeline()` / `parallel()` / schemas / budgets / `resumeFromRunId`) for fan-outs, verification loops, and large-scale runs.
  2. **Persistent agent collaboration** — named agents (`Agent(name:)`) + `SendMessage` + shared task lists (`TaskCreate` / `TaskUpdate`), with stage-boundary artifact freezing.
  3. **Sub-agent delegation** — lightweight one-shot parallel dispatch.
- **Workflow-native quality patterns.** Adversarial majority-vote verification, perspective-split checks, judge panels, loop-until-dry, multi-angle sweeps, and completeness critics.
- **Zero experimental flags.** Targets Claude Code's native multi-agent primitives out of the box.
- **Task-driven model selection.** Assigns `fable`, `opus`, or `sonnet` per agent based on complexity, horizon, autonomy, and latency—banning unjustified blanket model pins.
- **Continuous evolution (`/harness-kit:evolve`).** Captures deltas between your initial and current harness, generalizes execution feedback into principles, and updates agents, skills, and `CLAUDE.md` history safely.
- **Opt-in blind A/B evaluation (M1).** Compare one instruction change on identical isolated tasks across Claude Code, VS Code Copilot subagents, or GitHub Copilot CLI with counterbalanced A/B slots, typed assertions, position-bias reporting, and owner-gated decisions. [See M1 usage](#blind-ab-evaluation-m1).

## How the harness is generated

```text
Phase 0: Audit existing harness (new / extend / maintain)
Phase 1: Domain analysis (including control-flow shape of the work)
Phase 2: Execution mode & team architecture design
Phase 3: Agent definitions for the selected runtime
Phase 4: Skill generation
Phase 5: Orchestration and a minimal project instruction pointer
Phase 6: Verification & testing (structure, dry-run, A/B evals, trigger checks)
Phase 7: Maintenance — evolution via /harness-kit:evolve
```

## Install

### Via GitHub Marketplace

```text
/plugin marketplace add https://github.com/heraclex/harness-kit
/plugin install harness-kit@harness-kit
```

### Via Local Marketplace (During Development)

```text
/plugin marketplace add {path/to/harness-kit}
/plugin install harness-kit@harness-kit
```

### VS Code GitHub Copilot

#### Option A: Native VS Code Agent Plugin

Enable Agent Plugins in VS Code settings (`"chat.plugins.enabled": true`) and add `heraclex/harness-kit` to `"chat.plugins.marketplaces"` (or install from the Chat Customize / Plugins panel).

#### Option B: Install into Your Project or User Copilot Folder

```bash
# Project-local (.github/skills/, .github/agents/, .github/prompts/)
python3 scripts/install-vscode.py --target project --root /path/to/your-project

# Or user-global (~/.copilot/skills/, ~/.copilot/agents/)
python3 scripts/install-vscode.py --target user
```

Then select **`harness-architect`** in the VS Code Chat agent dropdown or run `/harness` and ask it to build a VS Code Copilot harness.

### As Global Skills (Claude Code Manual Copy)

```bash
cp -r skills/harness ~/.claude/skills/harness
cp -r skills/evolve ~/.claude/skills/harness-evolve
```

No environment variables or experimental flags are required.

## Usage

```text
build a harness for this project
design an agent team for <domain>
audit the existing harness
```

After running a generated harness:

```text
evolve the harness with this feedback
review the harness run and improve it
```

See [docs/quickstart.md](docs/quickstart.md) for a 5-minute walkthrough, or start from
[prompt_v2.template.md](prompt_v2.template.md) for a structured project-generation prompt
covering both runtimes, the evidence loop, and M1 evaluation (superseding the legacy
Claude-only [prompt_v1.template.md](prompt_v1.template.md)).

For multi-item delivery, ask: *"Use the [Milestone Delivery preset](skills/harness/references/worker-contract.md)
with the evidence loop. Propose the completion command, retry limits and human
approval points before writing files."* Optionally request a
[guardrail diff](skills/harness/references/guardrails.md) for Claude Code or VS Code
Copilot. Only the owner applies settings. The initial shell policy permits only
Git status and diff summaries through to normal permission checks.

The [bundled evidence helper](skills/harness/scripts/evolution.py) and
[M1 evaluation runner](skills/harness/scripts/evaluation.py), like the other bundled
scripts, use Python 3.10+ with no third-party packages. Run
`uv run python -m unittest discover -s tests -v` in this clone to verify failure routing,
restart recovery, regression proof, blind evaluation, mining, worktree evaluations
and VS Code installation.

#### Plan, decisions and viewer

Run from the project root (copy the scripts into `scripts/` like `evolution.py`):

```bash
python3 scripts/evolution.py plan M1-1 M1-2 --gate release-ok --needs M1-2=M1-1
python3 scripts/evolution.py next        # runnable, blocked, dropped, pending approvals, worklist_complete
python3 scripts/evolution.py approve release-ok --decision "owner signed off"
python3 scripts/evolution.py drop M1-2 --decision "Owner descoped this item"
python3 scripts/decisions.py add --phase build --item M1-1 --decision "retry" --why "flaky gate"
python3 scripts/decisions.py list
python3 scripts/visualizer.py --port 8765   # read-only, 127.0.0.1 only, no VS Code needed
python3 scripts/visualizer.py export --out ../replay.html   # one offline replay file, redacted
python3 scripts/traces.py hooks --write     # opt-in: record agent activity from CLI hooks
```

The viewer shows the live state and lets you replay the run with a scrubber: the
agent team (who started or delegated to whom), the discussion feed, gate results,
the program's epics and budget, and an attention banner for anything waiting on
you. It reads the program, runner and ledger journals, so it works without hooks.
Hook capture adds the lead's prompts, sub-agents and tool calls; see the
[trace schema](skills/harness/references/trace-schema.md). Copy `traces.py` and
`redaction.py` with `visualizer.py`; it imports both. The
[viewer design](docs/viewer-design.md) records its layout and color tokens.

See the [evidence loop](skills/harness/references/evolution-loop.md) for `--role`,
`--attempt`, amendments, owner-approved scope drops, structured failure findings
and the per-role scorecard. On POSIX hosts, optional `session-start` and
`session-stop` record lead handoffs and preserve an active-time budget across restarts.

For a [transcript-checked closing brief](skills/harness/references/run-audit.md),
run `preflight --plan-sha256 "$APPROVED_PIN"` after planning and before dispatch.
Name the producer with `start --role` and provide a canonical report at `finish`.
`next.worklist_complete` means delivery, not certification. Only a fresh audit of
the pinned plan, reports, decisions and local export with independent review of the
original records can return `certification: "certified"`.

For app-level verification, start from the
[verify-app template](skills/harness/references/verify-app-template.md).

#### Unattended wake-ups (opt-in)

After the owner approves unattended delivery of one frozen worklist, the
[wake-up runner](skills/harness/references/wake-up-runner.md) starts fresh worker
sessions until the worklist completes or needs the owner:

```bash
python3 scripts/runner.py observe   # report what would run; writes nothing
python3 scripts/runner.py wake      # dispatch once "mode": "dispatch" is set in _workspace/runner.json
python3 scripts/runner.py hold --reason "owner review"   # zero-write stop
```

It judges workers by commits and artifacts rather than printed progress, replaces
stalled workers, never resumes paused or escalated work and never pushes or merges.
Audited runs end with the same transcript-checked closing brief and independent review.

#### Multi-epic programs (opt-in)

For several epics, the owner commits each epic's acceptance commands and freezes a
roadmap. The [program runner](skills/harness/references/program-runner.md) then
drives the wake-up runner one epic at a time:

```bash
python3 scripts/program.py freeze   # validate and pin _workspace/program/roadmap.json
python3 scripts/program.py wake     # advance until complete, waiting or stopped
python3 scripts/program.py status   # epics, phases and budget; writes nothing
```

For each epic, the program:
- plans the work just in time against the merged code;
- verifies epics `1..N`;
- certifies the epic with the audit and an independent reviewer;
- opens one pull request per epic.

With the optional `review_rounds: N`, a rejected review runs up to `N` fix workers;
each new revision is verified, audited and reviewed again by a fresh reviewer.

`human-gate` epics wait for the owner to merge. `auto` epics merge through the
owner's merge command. The program never pushes the base branch, and stops at the
budget cap or a due consolidation pass with a closing brief.

### Blind A/B Evaluation (M1)

Before adopting a harness instruction change, preview the experiment without spending
quota using either the 1-case smoke example or the 4-scenario suite (`clean-finish`,
`reworded-repeat`, `interrupted-resume`, `required-human-stop`):

```bash
# Preview call budget (no model calls, no files written)
python3 skills/harness/scripts/evaluation.py \
  skills/harness/references/evaluation-suite.json \
  --runtime claude --model MODEL_ID

# Or preview for native VS Code Copilot subagents / Copilot CLI
python3 skills/harness/scripts/evaluation.py \
  skills/harness/references/evaluation-suite.json \
  --runtime vscode --model session-default
```

Live runs require explicit `--live` (Claude Code / Copilot CLI) or `--handoff`
(VS Code Copilot) flags plus `--max-calls` and per-call limits. Even trials
counterbalance A/B slot order and report `slot_wins` so position bias is visible.
Incomplete trials never count as a pass, and `accept` only recommends owner review.
Optional `must_pass` marks which `expect` fields are hard invariants; the rest are
scored and decide a pair before any judge.
See [evaluation-loop.md](skills/harness/references/evaluation-loop.md) for full details.

For a skill used with tools, `worktree_eval.py` runs a real agent per arm in its own
git worktree at the same revision and lets deterministic probes decide; contaminated
pairs (sibling paths, git history) are rejected as evidence:

```bash
python3 scripts/worktree_eval.py _workspace/suite/suite.json   # preview; writes nothing
python3 scripts/worktree_eval.py _workspace/suite/suite.json --live --max-runs 4
```

### Evolution mining (M4)

At a milestone boundary, mine the ledger and git reverts into deduplicated
candidates and keep the rule ↔ enforcer table honest. Replays add nothing, and
nothing edits the harness:

```bash
python3 scripts/mining.py history --baseline _workspace/mining/last.json
python3 scripts/mining.py table --check CLAUDE.md
python3 scripts/mining.py transcripts --opt-in SESSION.jsonl   # owner opt-in only
python3 scripts/mining.py triage _workspace/mining/proposals.json
```

See [Mine before choosing](skills/harness/references/evolution-loop.md#mine-before-choosing-m4).

### Choosing an Execution Mode

| Mode | Primitive | When |
|---|---|---|
| **Workflow orchestration** | `Workflow` scripts | Control flow is deterministic: enumerable fan-outs, verification loops, large scale, structured outputs |
| **Persistent agents** | `Agent(name:)` + `SendMessage` + tasks | Long-lived specialists that retain context; iterative feedback and negotiation |
| **Sub-agent delegation** | One-shot `Agent` calls | Fire-and-forget parallel work; results only |

The factory picks the mode from the **shape of the control flow**, not team size—and mixes modes per phase when needed.

## Generated Artifacts

**Claude Code target:**

```text
your-project/
├── .claude/
│   ├── agents/          # Agent definitions (who)
│   │   ├── analyst.md
│   │   ├── builder.md
│   │   └── qa.md
│   └── skills/          # Skills (how) + one orchestrator (who, when, in what order)
│       ├── analyze/SKILL.md
│       └── build/SKILL.md
└── CLAUDE.md            # Minimal pointer: trigger rule + change history
```

**VS Code GitHub Copilot target:**

```text
your-project/
└── .github/
    ├── copilot-instructions.md      # Minimal pointer: trigger rule + change history
    ├── agents/                      # Custom agents with tools & handoffs
    │   ├── domain-orchestrator.agent.md
    │   └── domain-verifier.agent.md
    ├── skills/                      # Or shared .agents/skills/ for dual-target repos
    │   └── domain-build/SKILL.md
    ├── prompts/                     # Optional slash prompts
    │   └── domain.prompt.md
    └── hooks/hooks.json             # Optional lifecycle guardrails
```

## Roadmap

The [adoption plan](PLAN_V1.md) builds on the blind evaluation runner, frozen
worklist, decision trail and read-only viewer. The unattended wake-up runner
(v0.1.0), evolution mining and worktree evaluations (v0.2.0), the multi-epic
program runner (v0.3.0), the live team view with replay (v0.4.0) and self-correcting
delivery with review rounds and unittest promotion (v0.5.0) are released;
each release states which of its gates were met by real runs. Cross-model review
and prompt ablation depend on more Pilot data. Future milestones stay opt-in and
off by default.

## Attribution & License

Licensed under Apache-2.0 ([LICENSE](LICENSE), [NOTICE](NOTICE)). Initially inspired by and adapted from [`revfactory/harness`](https://github.com/revfactory/harness).
