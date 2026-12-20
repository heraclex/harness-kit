---
name: evolve
description: "Harness evolution skill. Collects execution deltas and feedback from runs of an existing harness, generalizes lessons into principles, updates agents, skills, and orchestrators, and records the change history. Use when the user asks to 'evolve the harness', 'retrospect on the harness', 'apply this feedback to the harness', 'improve the harness', or 'fix what went wrong in the last harness run'. For building a new harness or redesigning architecture/agents, use harness-kit:harness."
---

# Harness Evolve — Continuous Harness Evolution

Turn repeated failures into checks, not a longer prompt. Collect evidence during a run;
change the harness only at a review boundary, within the user's approval.

## Workflow

### Phase 1: Collect the Delta

1. Read existing harness files across whichever target surfaces exist: `.claude/agents/`, `.claude/skills/`, `CLAUDE.md`, and/or `.github/agents/*.agent.md`, `.github/skills/`, `.agents/skills/`, `.github/copilot-instructions.md` (Change History table).
2. If inside a git repository, inspect harness history (`git log --oneline -- .claude/ .github/ .agents/ CLAUDE.md`) to see what changed since initial creation and why.
3. If `_workspace/` exists, inspect recent run artifacts to observe real execution evidence:
   - With `_workspace/evolution.jsonl`, use the project's approved `scripts/evolution.py status` from the root. Follow [the evidence loop](../harness/references/evolution-loop.md). Reconcile candidates, missing items and failed gates with reports. Check `next` for unfinished planned items, `status.roles`/`briefs` for per-role patterns and dropped rules, and `decisions.py list` for the trail. Never execute commands copied from a log.
   - Without the helper, group reports, reverted changes and corrections manually; don't install a new harness or invent missing observations.
   - Did the orchestrator actually write artifacts to the expected paths (or was it bypassed / dead code)?
   - Did outputs match the schema and quality standards defined in the skills?
4. Ask the user for feedback (skip if they already provided it):
   - *"What fell short or felt rough in the output?"*
   - *"Would you change anything about the agent roles or workflow order?"*
   - Never force feedback when none is given—but proactively propose improvements if any observational signal below appears.

**Observational Evolution Signals (propose even without explicit feedback):**
- The same type of correction appeared 2+ times across runs or turns.
- An agent repeatedly failed or retried for the same root cause.
- The user bypassed the orchestrator manually for a task it should have handled (likely trigger `description` gap).

### Phase 2: Classify Feedback & Map Targets

Group by broken invariant across files, gates and differently worded reports. Count
distinct work items separately from retries on one item. Record one example and a
reproduction for each class. Prioritize escapes from existing checks, then repeat
classes. Report proposed, deferred and rejected changes with reasons.

| Feedback Type | Target to Update | Example |
|---|---|---|
| Recurring, checkable error | Project invariant, type, lint or regression test | Two clients assume the wrong response shape -> assert the wire contract in the build gate |
| Output quality | That agent's `SKILL.md` | "Analysis was too shallow" -> add depth/evidence criteria to skill |
| Missing/wrong agent role | `.claude/agents/*.md` | "Needs security review too" -> route to `harness-kit:harness` Phase 0 extension |
| Workflow ordering | Orchestrator skill | "Run verification before formatting" -> reorder phases |
| Team topology | Orchestrator + agents | "These two roles overlap" -> merge or adjust handoff |
| Missed trigger | Skill `description` | "Didn't fire when I asked X" -> expand trigger phrases & examples |
| Wrong execution mode | Orchestrator skill | "Same fan-out runs slowly in chat" -> convert to `Workflow` mode |
| Cost / token bloat | Orchestrator + agent `model:` | "Too expensive for routine checks" -> tighten default fan-out, add `budget` check, lower routine role tier |

**Scope boundary:** Adding/removing agents or changing overall architecture belongs in `harness-kit:harness` (Phase 0 extension flow). `evolve` focuses on **refining and tuning the existing harness**.

### Phase 3: Generalize & Apply Changes

For a requested M1 comparison, stage **one** change as a separate instruction snapshot
before editing any live files. Follow [blind evaluation](../harness/references/evaluation-loop.md)
for Claude Code or Copilot. Report the decision, failed checks, missing trials, costs and
evidence directory. Stop after the report for evaluation-only requests, an inconclusive
or rejected result, or pending owner approval. A win does not replace structural proof.

1. **Prefer enforcement** — Make the error impossible by design or type, otherwise add a check that names the fix. If project code is out of scope, propose it to its owner; don't silently expand permissions. Reserve scoped prose for judgment.
2. **Prove the change** — Choose success criteria first. Run the same check against a known-bad example and the fixed project; reject unrelated failures and checks that pass both. Wire it into the earliest appropriate gate. For the evidence loop use `promote` and remove duplicate prose only after proof. For judgment rules compare old vs new on held-out examples with a blind reviewer; use `lesson` only for the affected role. Mark unverified work pending.
3. **One change at a time** — Apply changes incrementally and run Phase 4 validation after each edit so you know which change helped or hurt.
4. **Prevent regressions** — If a proposed change reverses an earlier Change History entry (e.g., previously shortened outputs, now lengthening them), alert the user and synthesize a balanced rule that satisfies both constraints.
5. **Preserve target language** — Write edits in the language already used by the target agent/skill files.

### Phase 4: Update History & Validate

1. Append a row to the **Change History** table in `CLAUDE.md` and/or `.github/copilot-instructions.md`:

```markdown
**Change History:**
| Date | Change | Target | Reason |
|---|---|---|---|
| 2026-11-30 | Add section-budget criteria | skills/report-writer | Reports were overly verbose in intro |
```

2. Validate modified file structure (YAML frontmatter, relative links, agent/skill name references, and `.agent.md` `handoffs:` / `tools:` if targeting VS Code Copilot).
3. If any `description` changed, test with at least 3 should-trigger and 3 near-miss boundary queries.
4. Confirm `CLAUDE.md` and/or `.github/copilot-instructions.md` matches the actual files on disk.

### Phase 5: Evolution Report

Summarize for the user:
- **Observed delta** (initial setup vs. current state)
- **Changes applied** and the generalized rationale behind each
- **Feedback intentionally skipped** (if any) and why
- **Expected impact** on the next run
- **Evidence and attention:** class -> enforcer or scoped rule, before/after results, gaps and decisions needed. Compare first-pass finishes and failures per item on comparable runs; no repeat observed is not proof of prevention.

## Principles

- **Deltas are an asset** — Never erase Change History; accumulated deltas turn each iteration into a stronger starting point.
- **No ungeneralized 1:1 patches** — Distill concrete incidents into principles instead of accumulating brittle rules.
- **One change per verification cycle** — Batching unrelated edits hides which change actually fixed the issue.
