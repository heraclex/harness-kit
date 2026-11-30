# Team Patterns, Quality Patterns & Agent Definitions

Supplements Phases 2-2 and 3 of `SKILL.md`, mapping six core team topologies and workflow-native quality patterns to Harness v2 execution modes.

---

## Contents

1. [Six Core Team Patterns](#1-six-core-team-patterns)
2. [Workflow-Native Quality Patterns](#2-workflow-native-quality-patterns)
3. [Composite Patterns](#3-composite-patterns)
4. [Choosing Agent Types](#4-choosing-agent-types)
5. [Agent Definition Structure](#5-agent-definition-structure)
6. [Agent Splitting Criteria](#6-agent-splitting-criteria)
7. [Agent Reuse Design](#7-agent-reuse-design)
8. [Skills vs. Agents](#8-skills-vs-agents)

---

## 1. Six Core Team Patterns

### 1-1. Pipeline
Sequential stages where each agent's output feeds the next (`[Analyze] -> [Design] -> [Build] -> [Verify]`).
- **Best when:** Stages strongly depend on prior outputs.
- **Recommended v2 mode:** Use **Workflow orchestration** (`pipeline()`) whenever items and stages can be listed upfront so each item advances immediately without waiting for stragglers. Use sequential sub-agents if human sign-off is required between stages.

### 1-2. Fan-out / Fan-in
Parallel independent specialists followed by synthesis (`[Split] -> [A | B | C] -> [Merge]`).
- **Best when:** Evaluating the same input from orthogonal angles (security, perf, tests, architecture).
- **Recommended v2 mode:** Prefer **Workflow orchestration** (`pipeline()` with `schema`, using `parallel()` only if deduplication or global comparison requires a barrier). For small 2–4 agent investigations needing live peer sharing, use Persistent Agents.

### 1-3. Expert Pool
Route each input only to the relevant specialist (`[Triage] -> { Expert A | Expert B | Expert C }`).
- **Best when:** Input types require distinct domain expertise.
- **Recommended v2 mode:** **Sub-agent delegation** for one-shot answers; switch to Persistent Agents (`name:`) if follow-up dialogue is expected.

### 1-4. Producer–Reviewer
Generator and verifier iterate up to a bounded retry limit (typically 2–3 rounds).
- **Best when:** Output quality must meet strict criteria.
- **Recommended v2 mode:** Use **Workflow orchestration** with adversarial verification when pass/fail rules are expressible upfront; use a **Persistent Agent pair** (`SendMessage`) when subjective critique requires retained revision context.

### 1-5. Supervisor
A central coordinator tracks state and dynamically assigns/re-balances work across workers.
- **Best when:** Task scope evolves dynamically mid-run.
- **Recommended v2 mode:** **Persistent Agent Collaboration** (`TaskCreate` + `SendMessage` + `TaskUpdate`). If task batches are known upfront, simplify to Workflow mode instead.

### 1-6. Hierarchical Delegation
Lead delegates to sub-coordinators (`[Lead] -> [Team Lead A] -> [Workers A1, A2]`).
- **Best when:** Problems decompose naturally into sub-teams.
- **Constraint:** Keep depth to **2 levels max** (and max 1 nested `workflow()` call) to prevent latency and context loss.

## 2. Workflow-Native Quality Patterns

Add these verification patterns whenever correctness and hallucination resistance matter:

| Pattern | Structure | When to Use |
|---|---|---|
| **Adversarial verification** | Spawn N independent verifiers per candidate finding; keep only findings ruled `confirmed` by majority vote. | Audits, reviews, fact-checking |
| **Perspective-split verification** | Assign distinct axes (correctness, security, reproducibility) to N verifiers instead of repeating identical prompts. | Multi-faceted defects |
| **Judge panel** | Generate N independent drafts, score blindly in parallel, and synthesize the winner plus strengths from runners-up. | Open-ended design or planning |
| **Loop-until-dry** | Repeat discovery passes until K consecutive passes return 0 unseen items; deduplicate against a `seen` set (not `confirmed`). | Exhaustive bug/edge-case hunting |
| **Multi-angle sweep** | Search in parallel across orthogonal dimensions (container, content, entities, timeline). | Broad discovery where one angle misses items |
| **Completeness critic** | Final agent tasked solely with finding blind spots, skipped criteria, or unverified claims before final synthesis. | Before merging outputs |
| **Explicit omission logging** | Whenever sampling or `top-N` caps scope, record excluded counts via `log()` and report them transparently. | Every partial/bounded sweep |

**Scaling rule:** Start lean (e.g., 1 verifier) for quick checks; scale to 3–5 adversarial verifiers per finding only when the user asks for a thorough/exhaustive audit.

## 3. Composite Patterns

Combine patterns per phase and explicitly label each phase's execution mode in the orchestrator:
- **Fan-out + Producer–Reviewer:** Parallel drafts reviewed independently (e.g., multi-language translation + native review).
- **Pipeline + Fan-out:** Sequential analysis -> parallel module implementation -> sequential integration tests.
- **Supervisor + Expert Pool:** Supervisor classifies incoming tickets and routes to domain specialists.
- **Sweep + Adversarial Verify + Completeness Critic:** Multi-angle search -> per-finding verification -> gap check -> final report.

## 4. Choosing Agent Types

| Type | Available Tools | Use When |
|---|---|---|
| `general-purpose` | All tools (including `WebSearch`, `WebFetch`) | One-off research, general edits, file updates |
| `Explore` | Read-only (no `Edit`/`Write`) | Locating code only (never for QA/audits that run tests) |
| `Plan` | Read-only (no `Edit`/`Write`) | Architecture and implementation planning |
| **Custom** (`.claude/agents/{name}.md`) | Configurable in frontmatter | Reusable domain specialists across sessions |

Use `isolation: 'worktree'` only when parallel agents may edit overlapping files, since worktree setup carries overhead.

## 5. Agent Definition Structure

```markdown
---
name: agent-name
description: "One or two sentences describing the role and trigger conditions."
# tools: Read, Grep, Glob, Bash   # Optional restriction (omit Edit/Write for read-only reviewers;
#                                 # include BOTH Write and Edit for agents that modify files)
# model: sonnet                   # Chosen via model-selection-guide.md; document rationale here
---

# Agent Name — One-Line Role Summary

You are a [role] specialist in [domain].

## Core Responsibilities
1. Responsibility 1
2. Responsibility 2

## Working Principles
- Principle 1 (include why so edge cases are judged consistently)
- Principle 2

## Input & Output Contract
- Input: [file paths, args, or upstream outputs]
- Output: [_workspace/ path or structured JSON]
- Format: [file structure or schema]

## Communication Rules (Persistent Agents Only)
- First check-in: Report the tools actually available in your session (to detect missing lazy-loaded tools).
- Receive from: [peers / leader]
- Send to: [peers / leader]
- Shared tasks: [TaskCreate / TaskUpdate expectations]

## Re-invocation
- Read prior artifacts before modifying anything.
- Apply targeted updates when given partial-revision feedback.

## Error Handling
- [How to handle missing/ambiguous input or failed checks]
```

For **Workflow-only agents**, replace "Communication Rules" with a **Structured Output** section specifying the JSON shape and noting that final text is parsed as return data rather than shown directly to the user.

**Tool restriction caveats:**
- Always give file-editing agents **both `Write` and `Edit`**; giving only `Write` forces full-file rewrites and causes agents to work around large files by writing elsewhere.
- Some lazy-loaded tools (such as `TaskCreate` / `TaskUpdate`) may be omitted in restricted sub-agent environments even when listed in `tools:`. Have persistent agents report their active tool list on first check-in so the leader can handle task updates if needed.

## 6. Agent Splitting Criteria

| Dimension | Split | Merge |
|---|---|---|
| Specialty | Distinct domain expertise | Overlapping expertise |
| Parallelism | Independent execution | Strictly sequential steps |
| Context load | Too much context for one agent | Small, short tasks |
| Reuse | Useful across multiple teams/workflows | Single-purpose step |

## 7. Agent Reuse Design

Compare against `.claude/agents/` before adding a new agent:
- Existing agent covers everything -> **reuse as-is**.
- Partial overlap and generalizable -> **extend existing agent** (check every orchestrator referencing it and re-run dry-run tests).
- Partial overlap but intentionally specialized -> **create dedicated agent**.
- Unrelated -> **create new agent**.

## 8. Skills vs. Agents

- **Agent (`.claude/agents/`):** *Who* executes (identity, principles, tool boundaries).
- **Skill (`.claude/skills/`):** *How* it is executed (procedures, templates, scripts).
- Connect shared workflows via explicit skill invocation; inline tiny (<50-line) single-agent procedures; load large domain docs on demand from `references/`.
