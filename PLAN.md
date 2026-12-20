# Harness Kit adoption plan

**Goal:** Let a generated team finish an approved worklist across sessions, stop
when a decision is needed, and show whether each harness change improved results.
This is a roadmap, not permission to run unattended or change a project's settings.

## Starting point

The optional [evidence loop](skills/harness/references/evolution-loop.md) in
v0.0.3 records failures by a lead-assigned class, preserves retry counts across
pauses, and checks the original completion command. A promoted check must reproduce
the expected failure on a bad example and pass on the fixed one. Role briefs keep
at most five reminders.

Three limits matter for the next iteration:

- A checkpoint can restore state, but it cannot start a session.
- A passing command and an evidence reference do not prove that every planned
  item, review or approval was covered.
- We have [blind testing guidance](skills/harness/references/skill-testing-guide.md),
  but no repeatable comparison of harness revisions on the same work.

## Adoption order

Start with a supervised pilot. Build **M1 and M2 in parallel** against its fixtures.
Use M3 to check the first unattended pilot. M4 and M5 can then use the same
evidence format. M6 needs M1's comparison runner, not an external model provider.

| Milestone | Priority | Capability | Depends on |
|---|---|---|---|
| M1 | High | Automated blind A/B evaluation | Pilot fixtures |
| M2 | High | Automatic wake-up and heartbeat | Pilot run contract |
| M3 | Medium | Independent end-of-run decision audit | Pilot evidence format |
| M4 | Medium | Automatic transcript mining | M3 evidence format |
| M5 | Medium | Cross-model adversarial review | M1, M3 |
| M6 | Later | Prompt ablation and optimization | M1 |

### Pilot: establish the baseline

- [ ] Run one small milestone with a human starting each session. Freeze the
  worklist, revision, verification commands, approval points and time/cost limits.
- [ ] Generate a project verification script from the approved commands. Confirm
  that a failed or skipped required check prevents a successful exit.
- [ ] Define a local evidence record linking each item and attempt to its revision,
  decision, reason, check result, approval and report path. Use it for M3 and M4.
- [ ] Capture sanitized fixtures for a clean finish, a reworded repeat, an
  interruption and a required human stop. Keep real transcripts in `_workspace/`.
- [ ] Record verified items / planned items, first-pass finishes / finished items,
  failures by class, human interventions, elapsed time and cost per verified item.
  Report missing measurements as unknown, not zero.

### M1. Automated blind A/B evaluation

- [x] Provide a [text-task runner](skills/harness/references/evaluation-loop.md)
  for Claude Code, VS Code Copilot and Copilot CLI, plus a 4-scenario suite
  ([evaluation-suite.json](skills/harness/references/evaluation-suite.json))
  covering clean finish, reworded repeat, interruption/resume and required human stop.
- [x] Run the current and candidate harness on identical isolated tasks. Fix the
  rubric, budget and acceptance threshold first. Shuffle anonymous outputs
  (counterbalanced across even trials with `slot_wins` reporting) and grade
  executable assertions before asking an independent judge about quality.
- [x] **Accept when:** a deliberately weakened harness loses on the seeded defect,
  an unchanged control shows no systematic advantage, and an incomplete trial
  never counts as a pass. Keep per-case results, costs and the unblinding key.
  - *Verified on Claude Code (`claude-sonnet-5-5`) & VS Code Copilot:*
    - Weakened control (8 calls, `$0.0226`): `reject` — candidate failed `reworded-repeat` and `interrupted-resume` (current won 2–0, slot wins A:1 / B:1).
    - Unchanged control (10 calls, `$0.0408`, balanced trials): `inconclusive` — 3 ties + 1 wording split (`slot_wins` tie:3 / B:1); self-adoption blocked.
    - Incomplete trials (live error/schema mismatch + 25 unit tests): `inconclusive` — halts further spend, preserves all planned pairs and `private/key.json`, exits nonzero.
    - 4-scenario suite (`claude-sonnet-5-5`, 9 calls, `$0.0304`): `accept` (all 4 deterministic checks passed; judge preferred slot B / `candidate` on `reworded-repeat`).
    - Native VS Code Copilot smoke test (3 calls): `reject` (current won 1–0). Re-run on real project fixtures once the supervised Pilot captures them.

### M2. Automatic wake-up and heartbeat

- [ ] Add an opt-in runner that reacts to completion events and checks for stalled
  work on a bounded timer. Start in observation mode: report what would run.
  Allow only one lead per worklist. Reconcile the checkpoint before any dispatch.
  Use lifecycle hooks only where supported and explicitly enabled by the owner.
- [ ] **Accept when:** duplicate wake-ups dispatch once, an interrupted run keeps
  its remaining budget, and no wake-up resumes paused, escalated, complete or
  inconsistent work. Test cancellation, lost permissions and exhausted budgets.
  Keep manual recovery available on runtimes without a supported launcher.

### M3. Independent end-of-run decision audit

- [ ] Give a fresh, read-only reviewer the original plan, decision trail, revision,
  approvals and gate reports. Compare these with what the lead claims is complete.
  Produce an **Attention** list of gaps, evidence links and decisions needed.
- [ ] **Accept when:** a missing planned item, stale sign-off, changed gate or
  unsupported success claim blocks a clean audit. A complete fixture passes.
  Run the first unattended pilot only after M2 and M3 pass their failure cases.

### M4. Automatic transcript mining

- [ ] With explicit opt-in, inspect new local reports and transcript segments at
  milestone boundaries. Deduplicate repeated descriptions of one incident.
  Propose a class, examples and a check or scoped lesson; do not edit the harness.
- [ ] **Accept when:** two independent examples produce one candidate, replaying
  the same input adds none, and a one-off or sensitive excerpt is not published.
  The owner can accept, defer or reject each proposal before `/evolve` acts.

### M5. Cross-model adversarial review

- [ ] Let independent, approved models challenge a change on the same revision.
  Require a reproducible example for blockers. Record disagreements and rejected
  findings; votes cannot override required checks or missing evidence.
- [ ] **Accept when:** the panel reproduces a seeded defect, rejects a plausible
  false positive and reports unavailable reviewers. Compare accuracy and cost
  against a single reviewer. Never send project content to an unapproved provider.

### M6. Prompt ablation and optimization

- [ ] Use M1 to compare full, domain-only and minimal instructions on held-out
  tasks. Keep mandatory constraints identical. Set the quality margin and token
  target before running at least three trials per variant per task.
- [ ] **Accept when:** the shorter version meets the token target without losing
  required behavior or exceeding the quality margin. Keep the original when
  evidence is inconclusive. Retain a regression case for each necessary rule.

## Rollout and rollback

Ship each capability separately, off by default, with tests and a rollback path.
Record the PR and measured result beside each completed milestone. Validate both
Claude Code and VS Code Copilot or document the manual fallback. Stop the runner
and return to supervised execution on a missed approval, duplicate action or
unsupported success claim. Preserve the evidence for review.

**Design references:** [pstack](https://github.com/cursor/plugins/tree/main/pstack)
inspired the autonomous run, blind evaluations, `/reflect`, `/interrogate`,
`/show-me-your-work` and `/no-prose` ideas. The [current team process](README.md#how-the-agent-team-works)
shows what is available before these milestones.
