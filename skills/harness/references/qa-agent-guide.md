# QA Agent Design Guide

Guidelines for designing QA agents inside a build harness, distilled from real integration defects so QA catches boundary mismatches rather than merely checking that files exist.

---

## Contents

1. [Defect Patterns QA Agents Often Miss](#1-defect-patterns-qa-agents-often-miss)
2. [Integration Coherence Verification](#2-integration-coherence-verification)
3. [QA Agent Design Principles](#3-qa-agent-design-principles)
4. [Workflow-Based QA](#4-workflow-based-qa)
5. [Verification Checklist Template](#5-verification-checklist-template)
6. [QA Agent Definition Template](#6-qa-agent-definition-template)

---

## 1. Defect Patterns QA Agents Often Miss

### 1-1. Boundary Contract Mismatches

Each module looks fine in isolation, yet fails at the integration seam:

| Seam | Mismatch Example | Why Missed |
|---|---|---|
| API response -> client hook | API returns `{ projects: [...] }`; hook expects `Project[]`. | Producer and consumer are inspected separately. |
| API field casing -> type def | API returns `thumbnailUrl` (`camelCase`); type expects `thumbnail_url` (`snake_case`). | Generic casts mask the mismatch at compile time. |
| Route file -> `href` link | Page lives at `/dashboard/create`; link targets `/create`. | File tree and link targets are never cross-checked. |
| State map -> `status` updates | Transition exists in map, but no code ever sets the final status. | Checked map definition only, not actual mutations. |
| API endpoint -> client caller | Backend endpoint exists, but no frontend hook calls it. | Endpoints and callers are not matched 1:1. |
| Immediate response -> async result | Endpoint returns `{ status }` (202), while UI reads final result fields. | Treated async ack type as final payload type. |

### 1-2. Why Static Type Checks Alone Miss These

- `fetchJson<Project[]>()` compiles cleanly even when the wire payload is `{ projects: [...] }`.
- `any`, casts, and generic parameters allow broken contracts to pass build checks.
- Confirming an API exists is different from proving its serialized shape matches every caller.

## 2. Integration Coherence Verification

Every QA agent must open **both producer and consumer code side-by-side** and compare contracts across four seams (illustrated with web apps, applicable to any stack):

1. **API payload vs. client types:** Compare serialization sites (e.g. `NextResponse.json()`) with caller types (`fetchJson<T>`), verifying wrappers (`{ data }`), casing, and 202 vs. final payloads.
2. **File routes vs. navigation links:** Extract URL patterns from route files (stripping `(group)` segments, keeping `[param]`) and verify every `href=`, `router.push(`, and `redirect(`.
3. **State machine transitions:** Compare allowed transitions in the state map against every write to `status`—flagging both illegal writes and dead/unreachable transitions.
4. **Endpoints vs. callers (1:1):** Match HTTP endpoints against client calls to catch orphaned endpoints or broken URLs.

## 3. QA Agent Design Principles

1. **Grant full inspection & execution tools:** Never use read-only `Explore` for QA—QA needs `Grep`, `Glob`, `Bash`, and file read/write tools to run scripts and verify contracts.
2. **Assert contract alignment, not existence:** Ask *"Does the API response shape match the hook type?"* rather than *"Does the API file exist?"*.
3. **Always read both sides of every seam together.**
4. **Run incremental QA:** Verify each module/endpoint as it finishes instead of waiting until the entire build ends.
5. **For the [evidence loop](evolution-loop.md):** Reproduce blockers on the reviewed revision. Return the class, command, input, expected and actual results, exit code and evidence path to the lead. Distinguish an unavailable check from a failed assertion. Rerun promoted checks before requesting independent review; a vote cannot replace a required test.

## 4. Workflow-Based QA

When seams can be enumerated upfront, run QA as a `Workflow` pipeline with adversarial re-verification:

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

const found = await pipeline(
  args.boundaries, // [{ api: '...', consumer: '...' }, ...]
  b => agent(`Read both sides and check contract mismatches: ${b.api} <-> ${b.consumer}`,
    { agentType: 'qa-inspector', phase: 'inspect', schema: FINDINGS }),
  r => parallel((r?.findings ?? []).map(f => () =>
    agent(`Adversarially verify whether this mismatch causes a real runtime failure: ${JSON.stringify(f)}`,
      { phase: 're-verify', schema: VERDICT }).then(verdict => ({ ...f, verdict }))
  ))
)

const confirmed = found.flat().filter(Boolean).filter(f => f.verdict?.status === 'confirmed')
return { confirmed }
```

## 5. Verification Checklist Template

```markdown
### Integration Coherence Verification

#### API & Client Wiring
- [ ] Serialized response shape matches client/hook expected types.
- [ ] Wrapper objects (`{ items: [...] }`) are unwrapped consistently.
- [ ] `snake_case` / `camelCase` mappings align across backend and client.
- [ ] Async 202 responses and final job payloads are handled distinctly.
- [ ] Every user-facing endpoint has an active caller.

#### Routing Integrity
- [ ] Every `href` / `router.push` / `redirect` resolves to a real route.
- [ ] Route groups `(group)` are omitted from URL paths; dynamic segments `[id]` match expected params.

#### State Machine Integrity
- [ ] Every defined transition is actually reachable in code.
- [ ] Every `status` write is permitted by the state map.
- [ ] Intermediate-to-terminal state transitions are wired end-to-end.

#### Data Flow Integrity
- [ ] DB column names -> API payload fields -> client types align, including nullable/optional fields.
```

## 6. QA Agent Definition Template

```markdown
---
name: qa-inspector
description: "QA specialist verifying spec compliance, cross-module integration coherence, and runtime behavior."
---

# QA Inspector

## Primary Role
Verify functional compliance and **cross-boundary integration coherence** by reading producer and consumer code side-by-side.

## Priority Order
1. **Integration Coherence (Highest)** — boundary contract mismatches cause runtime crashes.
2. **Spec Compliance** — APIs, state machines, and data models.
3. **Visual / UX Craft** — layout, typography, responsiveness.
4. **Code Hygiene** — dead code and naming consistency.

## Cross-Check Table
| Seam | Producer | Consumer |
|---|---|---|
| API payload | Serialization site | Client/hook expected type |
| Routing | Route file tree | `href`, `router.push` targets |
| State transitions | State map | All `status` mutation sites |
| Data schema | DB schema | API payload -> client types |

## Reporting & Fix Requests
- Report exact `file:line` references and concrete fixes directly to the responsible agent (or both sides for seam mismatches).
- Separate **Passed**, **Failed**, and **Unverified** items in the final report.
```

## Real-World Defect Reference

| Symptom | Seam | Root Cause |
|---|---|---|
| `projects?.filter is not a function` | API -> hook | API returns `{ projects: [] }`; hook expects `[]`. |
| 404 across dashboard links | Route -> `href` | Missing `/dashboard/` prefix in link targets. |
| Broken thumbnails | API -> UI | `thumbnailUrl` vs. `thumbnail_url` casing mismatch. |
| Selection never saves | API -> hook | Endpoint built, no hook calls it. |
| Stuck in pending state | State map -> code | Missing transition code to terminal status. |
| Crash reading `data.failedIndices` | 202 ack -> UI | UI reads background result fields on immediate 202 response. |
| 404 opening detail page | Route -> `href` | Mismatched route prefix. |
