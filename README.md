# claude-harness-kit

<p>
  <img src="https://img.shields.io/badge/Version-0.0.1-brightgreen.svg" alt="Version">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License"></a>
  <img src="https://img.shields.io/badge/Claude_Code-Plugin-purple.svg" alt="Claude Code Plugin">
  <img src="https://img.shields.io/badge/Execution_Modes-3-teal.svg" alt="3 Execution Modes">
  <img src="https://img.shields.io/badge/Patterns-6+Quality-orange.svg" alt="Patterns">
</p>

> **claude-harness-kit is an English-first team-architecture factory for Claude Code.** Forked from [`revfactory/harness`](https://github.com/revfactory/harness) (`v2.1.0`), it translates the entire meta-skill and reference catalog into idiomatic English as a clean v0.0.1 baseline for adding `pstack` verification rigor and `ECC` safety/lifecycle layers.

One sentence — **"build a harness for this project"** — and the plugin turns your domain description into custom `.claude/agents/`, `.claude/skills/`, and a tailored orchestrator.

## What Ships in v0.0.1

- **English-canonical meta-skills & references.** All skills (`harness`, `evolve`), templates, and all nine reference guides translated cleanly into English with zero non-English dependencies.
- **Three native Claude Code execution modes:**
  1. **Workflow orchestration** — deterministic JS scripts (`pipeline()` / `parallel()` / schemas / budgets / `resumeFromRunId`) for fan-outs, verification loops, and large-scale runs.
  2. **Persistent agent collaboration** — named agents (`Agent(name:)`) + `SendMessage` + shared task lists (`TaskCreate` / `TaskUpdate`), with stage-boundary artifact freezing.
  3. **Sub-agent delegation** — lightweight one-shot parallel dispatch.
- **Workflow-native quality patterns.** Adversarial majority-vote verification, perspective-split checks, judge panels, loop-until-dry, multi-angle sweeps, and completeness critics.
- **No experimental flags.** No `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` or legacy `TeamCreate`/`TeamDelete` APIs.
- **Task-driven model selection.** Assigns `fable`, `opus`, or `sonnet` per agent based on complexity, horizon, autonomy, and latency—never blanket-pinning every agent to a single top model.
- **`/claude-harness-kit:evolve`.** Captures deltas between your initial and current harness, generalizes execution feedback into principles, and updates agents, skills, and `CLAUDE.md` history safely.
- **v1 migration built in.** Detects legacy v1 artifacts (`TeamCreate`, `TeamDelete`, experimental flags) in Phase 0 and offers a mechanical migration path.

## Workflow

```text
Phase 0: Audit existing harness (new / extend / maintain — v1 artifacts detected here)
Phase 1: Domain analysis (including control-flow shape of the work)
Phase 2: Execution mode & team architecture design
Phase 3: Agent definitions (.claude/agents/)
Phase 4: Skill generation (.claude/skills/)
Phase 5: Orchestration & CLAUDE.md pointer
Phase 6: Verification & testing (structure, dry-run, A/B evals, trigger checks)
Phase 7: Maintenance — evolution via /claude-harness-kit:evolve
```

## Install

### Via Local Marketplace (During Development)

```text
/plugin marketplace add /Users/toanle/workspace/personal/claude-harness-kit
/plugin install claude-harness-kit@claude-harness-kit-marketplace
```

### Via GitHub Marketplace (After Pushing)

```text
/plugin marketplace add <your-github-user>/claude-harness-kit
/plugin install claude-harness-kit@claude-harness-kit-marketplace
```

### As Global Skills (Manual Copy)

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

See [docs/quickstart.md](docs/quickstart.md) for a 5-minute walkthrough.

### Choosing an Execution Mode

| Mode | Primitive | When |
|---|---|---|
| **Workflow orchestration** | `Workflow` scripts | Control flow is deterministic: enumerable fan-outs, verification loops, large scale, structured outputs |
| **Persistent agents** | `Agent(name:)` + `SendMessage` + tasks | Long-lived specialists that retain context; iterative feedback and negotiation |
| **Sub-agent delegation** | One-shot `Agent` calls | Fire-and-forget parallel work; results only |

The factory picks the mode from the **shape of the control flow**, not team size—and mixes modes per phase when needed.

## Generated Artifacts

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

## Migrating from v1

See [docs/migration-v1-to-v2.md](docs/migration-v1-to-v2.md). Summary: remove `TeamCreate`/`TeamDelete`/broadcast/flag references, convert fan-outs to `Workflow` scripts, rewrite remaining collaboration with named agents + `SendMessage`, and replace blanket `model: "opus"` pins with task-appropriate tiers. Phase 0 automates this when it detects v1 artifacts.

## Roadmap

- **v0.0.1 (Current):** Clean English-first fork of `revfactory/harness` v2.1.0.
- **Next:** Decorate with proof-based adversarial review and project verification generators inspired by `pstack`, plus lightweight safety/lifecycle hooks and EDD evals inspired by `ECC`.

## Attribution & License

Derived from [`revfactory/harness`](https://github.com/revfactory/harness) (`v2.1.0`, Apache-2.0). See [LICENSE](LICENSE) and [NOTICE](NOTICE).
