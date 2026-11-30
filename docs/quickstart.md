# Quickstart — Your First Harness in 5 Minutes

**What you get at the end:** A domain-specific `.claude/agents/` and `.claude/skills/` directory (3–5 tailored agents + skills + orchestrator) generated from a single sentence, plus one verified sample task run.

**Prerequisites:**
- Current Claude Code CLI (`claude --version`)
- Access to this repo locally or on GitHub

> Unlike v1 harnesses, **no environment variables or experimental flags are needed.** If you see `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS`, that is outdated v1 documentation.

---

## Step 1 — Add the Marketplace

From a local clone:

```text
/plugin marketplace add /Users/toanle/workspace/personal/claude-harness-kit
```

Or from GitHub once pushed:

```text
/plugin marketplace add <your-github-user>/claude-harness-kit
```

## Step 2 — Install the Plugin

```text
/plugin install claude-harness-kit@claude-harness-kit-marketplace
```

**Troubleshooting:** Run `/plugin list` to confirm `claude-harness-kit` is enabled. If installed but disabled, run `/plugin enable claude-harness-kit@claude-harness-kit-marketplace`.

## Step 3 — Generate a Harness from One Sentence

```text
claude "build a harness for a fintech credit risk evaluation team"
```

Other examples:
- `claude "build a harness for an e-commerce fraud-detection workflow"`
- `claude "design an agent team for open-source repository technical due diligence"`
- `claude "build a harness for an Azure + Databricks data pipeline delivery workflow"`

**Expected output:** Phase 0 status audit -> execution mode and team architecture proposal -> user confirmation -> 3–5 agent files, modular skills, orchestrator skill, and minimal `CLAUDE.md` pointer.

## Step 4 — Inspect Generated Files

```bash
ls -la .claude/agents/ .claude/skills/
```

**Troubleshooting:** If nothing was generated, verify the plugin is active via `/plugin list`, or explicitly start with `"build a harness for ..."`.

## Step 5 — Run a Sample Task

Pass a realistic ticket-style prompt to your new team:

```text
claude "Ticket FIN-427: A mid-market manufacturer ($80M revenue) applied for a $5M working-capital line. Evaluate (1) credit history red flags, (2) sector concentration vs. our existing portfolio, and (3) regulatory exposure, then produce a 1-page go/no-go memo."
```

The generated orchestrator skill triggers automatically and routes work through its designed execution mode (e.g., Producer-Reviewer or Expert Pool).

**Cost note:** Multi-agent runs can consume tens to hundreds of thousands of tokens per task. Generated orchestrators keep default fan-outs conservative and only expand when you explicitly ask for "exhaustive" or "comprehensive" coverage. You can also specify a token budget in your prompt (e.g. `+500k`), which `Workflow`-mode harnesses read via `budget.remaining()`.

## Next Steps

- To improve a harness after real usage: `"evolve the harness with this feedback"` -> triggers `/claude-harness-kit:evolve`.
- If a repo has legacy v1 harness artifacts: `"audit the existing harness"` -> Phase 0 proposes a clean v1-to-v2 migration ([migration-v1-to-v2.md](migration-v1-to-v2.md)).
