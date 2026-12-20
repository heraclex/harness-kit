# Quickstart — Your First Harness in 5 Minutes

**What you get at the end:** A domain-specific `.claude/agents/` and `.claude/skills/` directory (3–5 tailored agents + skills + orchestrator) generated from a single sentence, plus one verified sample task run.

**Prerequisites:**
- Current Claude Code CLI (`claude --version`) **or** VS Code with GitHub Copilot Chat (Python 3.10+ if using `scripts/install-vscode.py`)
- Access to this repo locally or on GitHub

> **No environment variables or experimental flags are needed.** `harness-kit` targets native multi-agent primitives in both Claude Code and VS Code GitHub Copilot.

---

## Step 1 — Install the Plugin

### Option A: Claude Code

From GitHub:

```text
/plugin marketplace add https://github.com/heraclex/harness-kit
/plugin install harness-kit@harness-kit
```

Or from a local clone:

```text
/plugin marketplace add /path/to/harness-kit
/plugin install harness-kit@harness-kit
```

**Troubleshooting:** Run `/plugin list` to confirm `harness-kit` is enabled. If installed but disabled, run `/plugin enable harness-kit@harness-kit`.

### Option B: VS Code GitHub Copilot

Either enable VS Code Agent Plugins (`"chat.plugins.enabled": true` and add `heraclex/harness-kit` to `"chat.plugins.marketplaces"`), or install locally with the helper script:

```bash
python3 /path/to/harness-kit/scripts/install-vscode.py --target project --root /path/to/your-project
# Or install globally for your user profile (~/.copilot/):
python3 /path/to/harness-kit/scripts/install-vscode.py --target user
```

Then select **`harness-architect`** in VS Code Chat's agent picker (or type `/harness` in a project install) and specify that you are targeting VS Code Copilot (or both Claude Code and VS Code).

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

The generated orchestrator skill triggers automatically and routes work through its designed execution mode (e.g., Producer–Reviewer or Expert Pool).

**Cost note:** Multi-agent runs can consume tens to hundreds of thousands of tokens per task. Generated orchestrators keep default fan-outs conservative and only expand when you explicitly ask for "exhaustive" or "comprehensive" coverage. You can also specify a token budget in your prompt (e.g. `+500k`), which `Workflow`-mode harnesses read via `budget.remaining()`.

## Optional: run a milestone team across sessions

Ask for the [evidence loop](../skills/harness/references/evolution-loop.md) during
generation or extension. Agree on required checks and human stops. With the helper
copied into your project, the lead can inspect progress and dispatch a scoped brief:

```sh
python3 scripts/evolution.py status
python3 scripts/evolution.py brief builder
```

`status` is read-only: no history means no evidence, not a successful run. After
an interruption, start a new session and ask the lead to reconcile the worklist with
the ledger and reports. Continue from the recorded action, not a fresh retry budget.
Keep `_workspace/` local across sessions. At a milestone boundary, ask `/evolve` to
review recurring classes, prove new checks and retire redundant instructions.

## Optional: compare two harness instructions

Ask `/harness-kit:evolve` in Claude Code or `/evolve` in VS Code Copilot:
*"Preview an M1 comparison of the current lead handoff and a version that asks
for a falsifiable prediction. Do not run models or apply changes yet."*

From this clone, preview the 1-case smoke example or the 4-scenario suite
without calling a model:

```sh
python3 skills/harness/scripts/evaluation.py skills/harness/references/evaluation-example.json --runtime claude --model MODEL_ID
python3 skills/harness/scripts/evaluation.py skills/harness/references/evaluation-suite.json --runtime claude --model MODEL_ID
```

For native VS Code Copilot use `--runtime vscode --model session-default`.
Use `--runtime copilot` with a supported model ID for the separate Copilot CLI.
See [M1 setup, spending limits and verdicts](../skills/harness/references/evaluation-loop.md)
before a live run. For generating a new project team with both the evidence loop
and M1 wired in, start from [prompt_v2.template.md](../prompt_v2.template.md).
The runner compares text decisions, not entire project builds.

## Next Steps

- To improve a harness after real usage: `"evolve the harness with this feedback"` -> triggers `/harness-kit:evolve`.
- To inspect or sync an existing project harness: `"audit the existing harness"` -> Phase 0 compares `.claude/` against `CLAUDE.md`.
