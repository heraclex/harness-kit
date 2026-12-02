# Real-World Team Examples

Five domain examples illustrating execution-mode selection and `harness-kit` syntax. See `execution-modes.md` for mode rules and `workflow-recipes.md` for script patterns.

---

## Example 1: Deep Research Team — Workflow Orchestration

**Pattern:** Fan-out / Fan-in + Adversarial Verification  
**Why Workflow:** Research axes are enumerable upfront, and per-claim verification can be expressed in code.

```text
[Main] Scope axes (official docs, press, community, background)
     → Workflow(script, args: { axes, topic, ws })
         phase 'research': pipeline(axes, axis => agent(..., { schema: FINDINGS }))
         phase 'verify':   adversarial fact-checkers per claim → majority 'confirmed' passes
         phase 'merge':    completeness critic checks for blind spots → targeted follow-up if needed
     → Main writes final report from validated structured output
```

Keep conflicting claims side-by-side with explicit sources rather than silently discarding one.

## Example 2: Sci-Fi Novel Writing Team — Hybrid (Persistent-Centered)

**Pattern:** Pipeline + Producer–Reviewer  
**Why Persistent:** Worldbuilder, character designer, and plot architect must continuously negotiate lore consistency while remembering earlier turns, whereas one-shot reviewers only return feedback.

```text
Step 1 (Persistent): Agent(name: "worldbuilder") + Agent(name: "character-designer")
                   + Agent(name: "plot-architect") in parallel
                   → TaskCreate(world, characters, plot with dependencies)
                   → Leader relays conflicts via SendMessage (e.g. "adjust only merchant class")
Step 2 (Sub-agent / Persistent): prose-stylist writes chapters from _workspace/ files
                   (give it `name:` if multi-round revisions are expected)
Step 3 (Parallel Sub-agents): science-consultant + continuity-manager review independently
Step 4 (Persistent): SendMessage revisions to named prose-stylist
```

If an agent may receive revision requests later, spawn it with `name:` from the start.

## Example 3: Comprehensive Code Review — Workflow Orchestration

**Pattern:** Fan-out + Adversarial Verification  
**Why Workflow:** Review dimensions (`security`, `perf`, `arch`, `test`) are known upfront and findings can be verified as they stream in.

```javascript
const FINDINGS = {
  type: 'object',
  required: ['findings'],
  properties: {
    findings: {
      type: 'array',
      items: {
        type: 'object',
        required: ['title', 'file', 'evidence'],
        properties: {
          title: { type: 'string' },
          file: { type: 'string' },
          evidence: { type: 'string' },
        },
      },
    },
  },
}

const VERDICT = {
  type: 'object',
  required: ['status', 'reason'],
  properties: {
    status: { type: 'string', enum: ['confirmed', 'refuted', 'uncertain'] },
    reason: { type: 'string' },
  },
}

const results = await pipeline(
  [
    { key: 'security', prompt: 'Review from a security perspective.' },
    { key: 'perf', prompt: 'Review from a performance perspective.' },
    { key: 'arch', prompt: 'Review from an architecture perspective.' },
    { key: 'test', prompt: 'Review from a testing perspective.' },
  ],
  d => agent(d.prompt, { phase: 'review', schema: FINDINGS }),
  r => parallel((r?.findings ?? []).map(f => () =>
    agent(`Verify this finding adversarially (confirmed / refuted / uncertain): ${JSON.stringify(f)}`,
      { phase: 'verify', schema: VERDICT }).then(verdict => ({ ...f, verdict }))
  ))
)

const confirmed = results.flat().filter(Boolean).filter(f => f.verdict?.status === 'confirmed')
```

## Example 4: Large-Scale Code Migration — Workflow or Supervisor

**Pattern:** Fan-out (if batches known upfront) or Supervisor (if scope shifts mid-run)

**Workflow option (with worktree isolation):**
```javascript
const MIGRATION_RESULT = {
  type: 'object',
  required: ['worktreePath', 'changedFiles'],
  properties: {
    worktreePath: { type: 'string', minLength: 1 },
    changedFiles: {
      type: 'array',
      minItems: 1,
      uniqueItems: true,
      items: { type: 'string', minLength: 1 },
    },
  },
}

const MIGRATION_VERDICT = {
  type: 'object',
  required: ['status', 'reason'],
  properties: {
    status: { type: 'string', enum: ['confirmed', 'refuted', 'uncertain'] },
    reason: { type: 'string' },
  },
}

const migrated = await pipeline(
  args.batches,
  b => agent(`Migrate batch and return worktreePath and changedFiles: ${b.files.join(', ')}`,
    { agentType: 'migrator', isolation: 'worktree', schema: MIGRATION_RESULT }),
  (r, b) => r && agent(
    `Verify migration in ${r.worktreePath}. Expected: ${b.files.join(', ')}. Changed: ${r.changedFiles.join(', ')}`,
    { agentType: 'qa-inspector', schema: MIGRATION_VERDICT }
  ).then(verdict => ({ ...r, verdict }))
)

const confirmed = migrated.filter(Boolean).filter(r => r.verdict?.status === 'confirmed')
return { confirmed }
```
Merge or cherry-pick `confirmed` worktrees sequentially, running integration tests after each merge. Report `refuted`/`uncertain` batches without merging.

**Supervisor option (dynamic repacking):**
```text
Leader registers batches via TaskCreate (with depends_on)
→ Agent(name: "migrator-1"), Agent(name: "migrator-2"), Agent(name: "migrator-3")
→ Inspect completion notifications, investigate failures via SendMessage, reassign via TaskUpdate
→ Run full integration suite once all tasks complete
```

## Example 5: Visual Asset Production — Persistent Creator + One-Shot Reviewer

**Pattern:** Producer–Reviewer (lightweight hybrid)  
**Why:** One creator needs memory across revisions; the reviewer only scores once per pass.

```text
Step 1: Agent(name: "artist") -> generates panels -> _workspace/panels/
Step 2: Agent(subagent_type: "panel-reviewer", prompt: "Review panels") -> PASS / FIX / REDO -> _workspace/review_report.md
Step 3: SendMessage({ to: "artist" }, "Regenerate only REDO panels (e.g., fix composition on panel 3)") — max 2 retries
```
If more than 50% of panels fail, suggest refining the upstream prompt rather than burning retries.

---

## Artifact Conventions

- **Agents:** `project/.claude/agents/{name}.md`
- **Skills:** `project/.claude/skills/{name}/SKILL.md`
- **Orchestrator:** Explicitly declares mode(s) per `orchestrator-template.md`
- **Intermediates:** `_workspace/{phase}_{agent}_{artifact}.{ext}` (retained post-run)
