# Workflow Script Recipes & Pitfalls

Copy-ready JavaScript patterns for Mode A (`Workflow` orchestration), supplementing Phase 5 of `SKILL.md`. All scripts must be **pure JavaScript** (no TypeScript annotations).

---

## Contents

1. [Base Skeleton](#1-base-skeleton)
2. [Fan-Out + Adversarial Verification](#2-fan-out--adversarial-verification)
3. [Judge Panel](#3-judge-panel)
4. [Loop-Until-Dry](#4-loop-until-dry)
5. [Token-Budget-Aware Loop](#5-token-budget-aware-loop)
6. [Custom Agent Types + Structured Output](#6-custom-agent-types--structured-output)
7. [Validation Checklist (Common Pitfalls)](#7-validation-checklist-common-pitfalls)

---

## 1. Base Skeleton

Every executable script starts with a literal `meta` export. Strings passed to `phase()` must match `meta.phases[].title` exactly.

```javascript
export const meta = {
  name: 'domain-task',
  description: 'One-line summary shown in permission prompts',
  phases: [
    { title: 'collect', detail: 'Inspect each target axis in parallel' },
    { title: 'verify', detail: 'Adversarially verify each candidate finding' },
  ],
}

phase('collect')
const raw = await pipeline(args.items, item =>
  agent(`Inspect ${item}...`, { label: `collect:${item}`, phase: 'collect', schema: COLLECT_SCHEMA }))

phase('verify')
// ...

return { result }
```

**Rules:**
- Prefer `pipeline()` over `parallel()`; use `parallel()` only when a full barrier is required to compare all items against each other.
- Pass dynamic item lists and timestamps via `args` (never hardcode lists or call `Date.now()`).

## 2. Fan-Out + Adversarial Verification

Each axis streams straight into verification as soon as its collection finishes—no barrier between axes.

```javascript
export const meta = {
  name: 'review-fanout-verify',
  description: 'Review across dimensions and adversarially verify every finding',
  phases: [{ title: 'review' }, { title: 'verify' }],
}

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
  args.dimensions, // e.g. [{ key: 'security', prompt: '...' }, { key: 'perf', prompt: '...' }]
  d => agent(d.prompt, { label: `review:${d.key}`, phase: 'review', schema: FINDINGS }),
  review => parallel((review?.findings ?? []).map(f => () =>
    agent(
      `Verify this finding adversarially. Return confirmed only with solid evidence, refuted if disproven, or uncertain if inconclusive: ${JSON.stringify(f)}`,
      { label: `verify:${f.file}`, phase: 'verify', schema: VERDICT }
    ).then(verdict => ({ ...f, verdict }))
  ))
)

const valid = results.flat().filter(Boolean)
const confirmed = valid.filter(f => f.verdict?.status === 'confirmed')
log(`Verified ${confirmed.length} of ${valid.length} candidate findings.`)
return { confirmed }
```

For stricter verification, run 3 independent verifiers per finding (on distinct angles like correctness, security, and reproducibility) and keep items with majority `confirmed`.

## 3. Judge Panel

Generate N independent drafts, score them blindly in parallel, and synthesize the final deliverable.

```javascript
export const meta = {
  name: 'design-judge-panel',
  description: 'Generate N independent drafts, score via a panel, and synthesize',
  phases: [{ title: 'draft' }, { title: 'judge' }, { title: 'synthesize' }],
}

const angles = args.angles?.length
  ? args.angles
  : ['MVP-first', 'risk-minimizing', 'UX-first']
const judgeCount = args.judgeCount ?? 3

phase('draft')
const drafts = (await parallel(angles.map(a => () =>
  agent(`Draft an independent proposal from a ${a} perspective: ${args.brief}`,
    { label: `draft:${a}`, phase: 'draft' })
))).filter(Boolean)

log(`Completed ${drafts.length} of ${angles.length} drafts.`)
if (!drafts.length) return { error: 'No drafts completed.', drafts: [] }

phase('judge') // Synchronization barrier required to compare all drafts
const SCORE = {
  type: 'object',
  required: ['scores'],
  properties: {
    scores: {
      type: 'array',
      items: {
        type: 'object',
        required: ['index', 'score', 'strengths'],
        properties: {
          index: { type: 'integer' },
          score: { type: 'number' },
          strengths: { type: 'string' },
        },
      },
    },
  },
}

const judged = (await parallel(Array.from({ length: judgeCount }, (_, j) => () =>
  agent(`Score these ${drafts.length} proposals:\n${drafts.map((d, i) => `[${i}] ${d}`).join('\n---\n')}`,
    { label: `judge:${j}`, phase: 'judge', schema: SCORE })
))).filter(Boolean)

if (!judged.length) return { error: 'No judge scores returned.', drafts }

phase('synthesize')
const ranked = drafts.map((_, i) => {
  const scores = judged.flatMap(r => r.scores.filter(x => x.index === i).map(x => x.score)).filter(Number.isFinite)
  return scores.length
    ? { index: i, average: scores.reduce((a, b) => a + b, 0) / scores.length }
    : null
}).filter(Boolean)

if (!ranked.length) return { error: 'No valid per-draft scores.', drafts, judged }

const winner = ranked.reduce((best, item) => item.average > best.average ? item : best).index
const finalDraft = await agent(
  `Produce the final deliverable based on the top-scoring draft while incorporating strengths noted in other drafts.\nTop draft:\n${drafts[winner]}\nReviews:\n${JSON.stringify(judged)}`,
  { phase: 'synthesize' }
)

if (!finalDraft) return { error: 'Synthesis failed.', drafts, judged, winner }
return finalDraft
```

## 4. Loop-Until-Dry

Repeat sweeps until `dryLimit` consecutive passes find zero new items. Always deduplicate against `seen` (not `confirmed`) so rejected candidates do not re-trigger endless loops.

```javascript
const finders = args.finders ?? []
const dryLimit = args.dryRuns ?? 2
const findingKey = f => JSON.stringify([f.file ?? '', f.title ?? '', f.evidence ?? ''])
const seen = new Set()
const confirmed = []

if (!finders.length) return { confirmed, error: 'No finder definitions supplied.' }

let dry = 0
while (dry < dryLimit) {
  const found = (await parallel(finders.map(f => () =>
    agent(f.prompt, { phase: 'search', schema: FINDINGS })
  ))).filter(Boolean).flatMap(r => r.findings)

  const fresh = found.filter(b => !seen.has(findingKey(b)))
  if (!fresh.length) { dry++; continue }

  dry = 0
  fresh.forEach(b => seen.add(findingKey(b)))

  const judged = await parallel(fresh.map(b => () =>
    agent(
      `Verify this finding adversarially (confirmed / refuted / uncertain): ${JSON.stringify(b)}`,
      { phase: 'verify', schema: VERDICT }
    ).then(v => ({ b, ok: v?.status === 'confirmed' }))
  ))
  confirmed.push(...judged.filter(Boolean).filter(x => x.ok).map(x => x.b))
  log(`Confirmed total: ${confirmed.length} (${fresh.length} new candidates checked).`)
}
return { confirmed }
```

## 5. Token-Budget-Aware Loop

Always check `budget.total` first, because unbounded sessions return `Infinity` for `budget.remaining()`.

```javascript
const findings = []
while (budget.total && budget.remaining() > 50_000) {
  const r = await agent('Run next discovery pass.', { schema: FINDINGS })
  if (r) findings.push(...r.findings)
  log(`Found ${findings.length} items; ~${Math.round(budget.remaining() / 1000)}k tokens left.`)
}
```

## 6. Custom Agent Types + Structured Output

```javascript
const r = await agent(
  'Verify _workspace/02_draft.md and return findings.',
  {
    agentType: 'qa-inspector', // .claude/agents/qa-inspector.md
    schema: FINDINGS,
    effort: 'high',
    // isolation: 'worktree',  // Use only when concurrent agents edit files
  }
)
```

## 7. Validation Checklist (Common Pitfalls)

Check every item during Phase 6-2:

| Pitfall | Failure Mode | Fix |
|---|---|---|
| Variables/expressions in `meta` | Script fails to parse | Use literals only in `meta` |
| TypeScript annotations | Script fails to parse | Pure JavaScript only |
| `Date.now()` / `Math.random()` / `new Date()` | Breaks resume replay checks | Pass timestamps/seeds via `args` |
| Missing `.filter(Boolean)` | `null` from failed `agent()` crashes downstream | Filter `pipeline()` / `parallel()` results before reading |
| Unnecessary `parallel()` barrier | Fast branches stall on slowest branch | Use `pipeline()` unless comparing all results |
| Mismatched `phase()` titles | Progress groups break | Match `phase()` strings to `meta.phases[].title` |
| Global `phase()` inside parallel branches | Progress blocks collide | Set `opts.phase` per `agent()` call |
| Deduplicating by `confirmed` instead of `seen` | Refuted items loop forever | Track all discovered keys in `seen` |
| Missing `budget.total` guard | Unlimited loop hits call cap | Use `while (budget.total && ...)` |
| Silent truncation (`top-N`) | Claims full coverage when items were skipped | Log excluded counts via `log()` |
| Ignoring `journal` on empty results | Treats cached empty output as success | Inspect transcript `journal` before diagnosing |
| Pre-writing script files needlessly | Extra round-trips | Pass code inline via `script`; edit saved path on retries |
