# VS Code GitHub Copilot Adapter

Target reference for generating and evolving multi-agent harnesses in **VS Code GitHub Copilot Chat** (or dual-target `claude-code` + `vscode-copilot` repositories), supplementing `SKILL.md`.

---

## Contents

1. [Runtime Differences vs. Claude Code](#1-runtime-differences-vs-claude-code)
2. [Target Directory Layout](#2-target-directory-layout)
3. [Custom Agents & Handoffs (`.github/agents/*.agent.md`)](#3-custom-agents--handoffs-githubagentsagentmd)
4. [Skills & Prompt Files](#4-skills--prompt-files)
5. [Execution Mode Mapping](#5-execution-mode-mapping)
6. [Lifecycle Hooks (`.github/hooks/hooks.json`)](#6-lifecycle-hooks-githubhookshooksjson)
7. [Pointer & Change History (`.github/copilot-instructions.md`)](#7-pointer--change-history-githubcopilot-instructionsmd)

---

## 1. Runtime Differences vs. Claude Code

| Concept | Claude Code | VS Code GitHub Copilot |
|---|---|---|
| **Agent definitions** | `.claude/agents/<name>.md` | `.github/agents/<name>.agent.md` (or `~/.copilot/agents/`) |
| **Skills** | `.claude/skills/<name>/SKILL.md` | `.github/skills/<name>/SKILL.md` (also discovers `.agents/skills/` and `.claude/skills/`) |
| **Slash prompts** | Skill / plugin commands | `.github/prompts/<name>.prompt.md` |
| **Trigger pointer** | `CLAUDE.md` | `.github/copilot-instructions.md` |
| **Subagents** | `Agent` tool | Subagent delegation (`runSubagent` / `agent` tool; isolated context per call) |
| **Stage chaining** | Persistent `SendMessage` / `Workflow` | **`handoffs:`** frontmatter in `.agent.md` + `_workspace/` files |
| **Workflow JS (`pipeline()`, `schema`)** | Native `Workflow` tool | Not available — orchestrator agent sequences/fans out subagent calls |
| **Persistent `SendMessage` peers** | Native `Agent(name:)` + `SendMessage` | Not available — subagents are stateless per call; pass state via `_workspace/` |
| **Model & tool fields** | `opus` / `sonnet` / `fable`; `Read, Grep, Bash` | Copilot tool names (`read`, `search`, `edit`, `shell`, `agent`); omit `model:` to use session default or specify Copilot-supported models |
| **Hooks** | `hooks/hooks.json` | `.github/hooks/hooks.json` (when enabled) |

## 2. Target Directory Layout

When generating for **`vscode-copilot`**:

```text
your-project/
├── .github/
│   ├── copilot-instructions.md              # Minimal trigger pointer + Change History
│   ├── agents/
│   │   ├── <domain>-orchestrator.agent.md   # Main selectable agent (with handoffs / subagents)
│   │   ├── <specialist>.agent.md            # Subagent worker (`user-invocable: false` if internal)
│   │   └── <verifier>.agent.md              # Read-only or test-running verifier
│   ├── skills/                              # Or `.agents/skills/` when targeting `both`
│   │   └── <skill-name>/SKILL.md
│   ├── prompts/                             # Optional slash-command entry points
│   │   └── <domain>.prompt.md
│   └── hooks/                               # Optional deterministic PreToolUse / PostToolUse guards
│       └── hooks.json
└── _workspace/                              # Intermediate artifacts (gitignored)
```

**Dual-target (`both`) rule:** Place shared skills under `.agents/skills/<name>/SKILL.md` (or `.claude/skills/` since VS Code Copilot also discovers `.claude/skills/`), keep `.claude/agents/*.md` + `CLAUDE.md` for Claude Code, and keep `.github/agents/*.agent.md` + `.github/copilot-instructions.md` for VS Code Copilot. Never duplicate identical skill bodies in two folders when `.agents/skills/` or `.claude/skills/` covers both.

## 3. Custom Agents & Handoffs (`.github/agents/*.agent.md`)

Use VS Code's `.agent.md` YAML frontmatter:

```markdown
---
name: domain-orchestrator
description: "Coordinates <domain> research, implementation, and verification across specialized subagents."
target: vscode
tools: ['read', 'search', 'edit', 'shell', 'agent']
user-invocable: true
disable-model-invocation: false
handoffs:
  - label: "Run Verifier"
    agent: domain-verifier
    prompt: "Verify the artifacts in _workspace/ and report confirmed findings only."
    send: false
---

# Domain Orchestrator

Coordinate the workflow using isolated subagents and `_workspace/` files...
```

### Internal Subagent Example (Hidden from Picker)

Set `user-invocable: false` on helper specialists that should only be invoked by the orchestrator or via handoffs:

```markdown
---
name: domain-verifier
description: "Read-only adversarial verifier checking artifacts in _workspace/ against spec and tests."
target: vscode
tools: ['read', 'search', 'shell']
user-invocable: false
---

# Domain Verifier

Inspect both producer outputs and target code/tests. Return only evidence-backed findings...
```

### Agent Frontmatter Rules for VS Code

- **Read-only reviewers:** Omit `'edit'` and `'shell'` (or keep `'shell'` only when running read-only test/verification commands) so reviewers cannot silently alter code.
- **File editors:** Include both `'read'` and `'edit'` (and `'search'`).
- **Orchestrators:** Include `'agent'` (and `'read'`, `'search'`) so the orchestrator can dispatch subagents.
- **Model selection:** Omit `model:` by default so VS Code uses the user's active Copilot model without failing on unavailable slugs; add `model:` only when the user explicitly selects valid Copilot models.
- **Handoffs:** Use `send: false` when the user should inspect/confirm before starting the next stage, and `send: true` only for deterministic automated stage transitions.

## 4. Skills & Prompt Files

### Skills (`.github/skills/<name>/SKILL.md`)

```markdown
---
name: domain-build
description: "Implements <domain> deliverables using repository conventions and _workspace/ specs."
argument-hint: "[ticket-or-scope]"
user-invocable: true
disable-model-invocation: false
---

# Domain Build
...
```

Keep `SKILL.md` under 500 lines and move heavy references into `references/` and deterministic helpers into `scripts/` (identical progressive disclosure to Claude Code).

### Prompt Files (`.github/prompts/<name>.prompt.md`)

Add `.prompt.md` files only when the user wants explicit `/command` templates in VS Code Chat:

```markdown
---
description: "Start the <domain> orchestrator workflow for a task or ticket."
agent: domain-orchestrator
---

Run the <domain> workflow for: ${input:task:Describe the task or ticket}
```

## 5. Execution Mode Mapping

Because VS Code Copilot Chat lacks Claude Code's `Workflow` JS engine and persistent `SendMessage` peers, translate `SKILL.md` Phase 2 execution modes as follows:

| Architecture Need | Claude Code Mode | VS Code Copilot Equivalent |
|---|---|---|
| Enumerable fan-out / parallel review | Mode A (`Workflow` JS `pipeline()`) | **Orchestrator + Subagent Fan-Out:** Orchestrator invokes subagents per item/axis, writes `_workspace/{phase}_{agent}_{artifact}.{ext}`, and aggregates results. |
| Sequential multi-stage pipeline | Mode A `pipeline()` or Mode B | **Handoff Chain (`handoffs:`)** between stage `.agent.md` files, passing `_workspace/` artifact paths cleanly across context resets. |
| Iterative Producer–Reviewer loop | Mode B (`Agent(name:)` + `SendMessage`) | **Bounded Subagent Loop:** Orchestrator dispatches builder subagent -> writes `_workspace/` -> dispatches verifier subagent -> loops up to `N` retries (typically 2–3) passing prior feedback file paths. |
| One-shot specialist lookup | Mode C (`Agent`) | **Single Subagent Call** (`user-invocable: false` helper `.agent.md`). |

All quality patterns (adversarial verification, perspective-split checks, judge panels, loop-until-dry, completeness critics) still apply—orchestrated via subagent calls and `_workspace/` files instead of JS `pipeline()` calls.

For an approved [long-running team](evolution-loop.md), keep the orchestrator as the only
ledger writer. Run the project helper from the root with approved shell access, pass scoped
briefs and evidence paths to stateless subagents, and check `status` on every handoff.
Honor the smaller of the project and helper retry budgets. Use `send: false` at human gates.

For [M1 comparisons](evaluation-loop.md), preview `scripts/evaluation.py` from the
installed harness skill with `--runtime vscode`. After approval, use `--handoff`
to dispatch independent workers, then `--collect` before dispatching any judges.
Do not give workers or judges the surrounding chat. `--runtime copilot` instead
uses a separately signed-in GitHub Copilot CLI; never switch providers silently.

## 6. Lifecycle Hooks (`.github/hooks/hooks.json`)

When the user requests deterministic guardrails (e.g., blocking destructive shell commands, formatting on edit, checking secrets before commits), generate `.github/hooks/hooks.json`:

```json
{
  "version": 1,
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "shell",
        "command": "node .github/hooks/scripts/guard-shell.mjs",
        "timeoutSec": 10
      }
    ]
  }
}
```

Keep hook scripts small, cross-platform (Node.js), and non-blocking unless a hard safety boundary is violated.

## 7. Pointer & Change History (`.github/copilot-instructions.md`)

Append only a minimal pointer and change history to `.github/copilot-instructions.md` (mirroring `CLAUDE.md` without duplicating full agent/skill catalogs):

```markdown
## Harness: {Domain Name}

**Goal:** {One-line summary of the harness goal}

**Trigger:** Select the `{domain}-orchestrator` custom agent (or invoke `/{domain}`) for tasks involving {domain}. Simple standalone questions may be answered directly.

**Change History:**
| Date | Change | Target | Reason |
|---|---|---|---|
| {YYYY-MM-DD} | Initial setup with harness-kit | All | - |
```
