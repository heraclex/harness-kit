# Skill Testing & Iterative Improvement Guide

Methods for validating generated skills and iterating systematically, supplementing Phase 6 of `SKILL.md`.

---

## Contents

1. [Testing Overview](#1-testing-overview)
2. [Writing Test Prompts](#2-writing-test-prompts)
3. [With-Skill vs. Baseline Execution](#3-with-skill-vs-baseline-execution)
4. [Workflow-Based Blind A/B Testing](#4-workflow-based-blind-ab-testing)
5. [Quantitative Assertion Grading](#5-quantitative-assertion-grading)
6. [Specialized Evaluation Roles](#6-specialized-evaluation-roles)
7. [Iterative Improvement Loop](#7-iterative-improvement-loop)
8. [Trigger (`description`) Evaluation](#8-trigger-description-evaluation)
9. [Test Workspace Layout](#9-test-workspace-layout)

---

## 1. Testing Overview

Combine **qualitative review** (human judgment on tone, design, clarity) with **quantitative assertion grading** (objective pass/fail checks on files, data, and code behavior):

`Draft -> Test Run -> Grade -> Generalize & Improve -> Re-test`

## 2. Writing Test Prompts

Write prompts that sound like real user requests—concrete file paths, realistic context, varied phrasing (formal, casual, terse), and occasional implicit intent. Start with 2–3 prompts covering a primary case, an edge case, and a multi-part request.

## 3. With-Skill vs. Baseline Execution

For each test prompt, launch two sub-agents in parallel in one message:
- **With-skill:** Reads `SKILL.md` first; saves outputs to `_workspace/iteration-N/eval-{id}/with_skill/outputs/`.
- **Baseline:** Runs the same prompt without the skill (or against the prior version when iterating); saves outputs to `_workspace/iteration-N/eval-{id}/without_skill/outputs/`.

Capture `total_tokens` and `duration_ms` into `timing.json` as soon as completion notifications arrive.

## 4. Workflow-Based Blind A/B Testing

For a repeatable comparison of **instruction revisions**, use [M1 blind evaluation](evaluation-loop.md)
on either runtime. For Claude Code file-producing tasks, the following separate `Workflow`
recipe illustrates fan-out with user consent. It is not an M1 verdict. Compare every
planned case with the returned results; a missing required output or grade blocks adoption.

```javascript
export const meta = {
  name: 'skill-ab-test',
  description: 'Run with-skill vs baseline in parallel and grade blindly',
  phases: [{ title: 'run' }, { title: 'grade' }],
}

const RUN_RESULT = {
  type: 'object',
  required: ['saved', 'files'],
  properties: {
    saved: { type: 'boolean' },
    files: { type: 'array', minItems: 2, items: { type: 'string', minLength: 1 } },
  },
}

const SLOT_GRADE = {
  type: 'object',
  required: ['expectations', 'summary'],
  properties: {
    expectations: {
      type: 'array',
      items: {
        type: 'object',
        required: ['text', 'passed', 'evidence'],
        properties: {
          text: { type: 'string' },
          passed: { type: 'boolean' },
          evidence: { type: 'string' },
        },
      },
    },
    summary: {
      type: 'object',
      required: ['passed', 'failed', 'total', 'pass_rate'],
      properties: {
        passed: { type: 'integer' },
        failed: { type: 'integer' },
        total: { type: 'integer' },
        pass_rate: { type: 'number' },
      },
    },
  },
}

const GRADE = {
  type: 'object',
  required: ['A', 'B', 'comparison'],
  properties: {
    A: SLOT_GRADE,
    B: SLOT_GRADE,
    comparison: {
      type: 'object',
      required: ['preferred', 'reason'],
      properties: {
        preferred: { type: 'string', enum: ['A', 'B', 'tie'] },
        reason: { type: 'string' },
      },
    },
  },
}

const results = await pipeline(
  args.evals, // [{ id, prompt, assertions, skillPath, withSkillSlot: 'A' | 'B' }]
  e => {
    const withSkillSlot = e.withSkillSlot === 'B' ? 'B' : 'A'
    const baselineSlot = withSkillSlot === 'A' ? 'B' : 'A'
    return parallel([
      () => agent(
        `${e.prompt}\n\nRead and follow ${e.skillPath} first. Save outputs to ${args.ws}/${e.id}/with_skill/outputs/ and mirror copies to ${args.ws}/${e.id}/blind/${withSkillSlot}/outputs/. Return all saved file paths.`,
        { label: `with:${e.id}`, phase: 'run', schema: RUN_RESULT }),
      () => agent(
        `${e.prompt}\n\nSave outputs to ${args.ws}/${e.id}/without_skill/outputs/ and mirror copies to ${args.ws}/${e.id}/blind/${baselineSlot}/outputs/. Return all saved file paths.`,
        { label: `base:${e.id}`, phase: 'run', schema: RUN_RESULT }),
    ])
  },
  (runs, e) => {
    const completed = (runs ?? []).filter(Boolean)
    if (completed.length !== 2 || completed.some(r => !r.saved || r.files.length < 2)) {
      log(`${e.id}: missing outputs from with_skill or baseline; skipping grade.`)
      return null
    }
    return agent(
      `Verify both ${args.ws}/${e.id}/blind/A/outputs/ and ${args.ws}/${e.id}/blind/B/outputs/ contain files first. Score A and B independently and choose preferred (A, B, or tie). To stay blind, do NOT open eval_metadata.json, with_skill/, or without_skill/. Assertions: ${JSON.stringify(e.assertions)}`,
      { label: `grade:${e.id}`, phase: 'grade', schema: GRADE }
    )
  }
)

const mapped = args.evals.map((e, i) => {
  const grade = results[i]
  if (!grade) return { evalId: e.id, incomplete: true }
  const withSkillSlot = e.withSkillSlot === 'B' ? 'B' : 'A'
  const baselineSlot = withSkillSlot === 'A' ? 'B' : 'A'
  return {
    evalId: e.id,
    withSkill: grade[withSkillSlot],
    baseline: grade[baselineSlot],
    comparison: {
      preferred: grade.comparison.preferred === 'tie'
        ? 'tie'
        : grade.comparison.preferred === withSkillSlot ? 'with_skill' : 'baseline',
      reason: grade.comparison.reason,
    },
  }
})

return { results: mapped, incomplete: mapped.some(r => r.incomplete) }
```

## 5. Quantitative Assertion Grading

- Write assertions that test **observable differentiation** between with-skill and baseline runs.
- Automate deterministic checks in scripts wherever possible.
- Remove or tighten assertions that both baseline and with-skill pass 100% of the time (non-discriminating assertions).

## 6. Specialized Evaluation Roles

- **Grader:** Checks assertions with cited evidence and audits assertion quality.
- **Blind Comparator:** Evaluates randomized `A`/`B` outputs without knowing which used the skill.
- **Analyzer:** Identifies noisy assertions, high-variance cases, and token/latency trade-offs after 3+ iterations.

## 7. Iterative Improvement Loop

1. Generalize feedback into principles; remove instructions that cause wasted work; bundle repeated helper scripts into `scripts/`.
2. Re-run all evals into a new `iteration-{N+1}/` directory (never overwrite prior iterations).
3. Compare before/after results and repeat until satisfied or gains plateau.

## 8. Trigger (`description`) Evaluation

1. Write **20 queries**: 10 realistic `should-trigger` queries (varied phrasing, implicit intent) and 10 near-miss `should-NOT-trigger` queries (similar domain keywords, different tool/skill needed).
2. Check for collisions against all existing skill `description` entries and clarify scope/exclusions if needed.
3. *(Optional automated tuning)*: Split 60% train / 40% test, iterate `description` up to 5 rounds, and select the version with best **test-set** accuracy (never optimize blindly on train accuracy).

## 9. Test Workspace Layout

```text
_workspace/
├── iteration-1/
│   ├── eval-descriptive-name/
│   │   ├── eval_metadata.json
│   │   ├── with_skill/    (outputs/ + timing.json + grading.json)
│   │   ├── without_skill/ (outputs/ + timing.json + grading.json)
│   │   └── blind/         (A/outputs/ + B/outputs/)
│   └── benchmark.json
├── iteration-2/
└── evals/evals.json
```

Retain `_workspace/` for auditability and regression comparisons.
