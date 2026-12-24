# Harness Kit adoption plan — v1

**Goal:** Let a generated team finish an approved worklist across sessions until a
checkable completion predicate is met, enforce guardrails with checks instead of
reminders, stop only for irreversible or escalated decisions, and show whether each
harness change improved results.

This is a roadmap, not permission to run unattended or change a project's settings.
It is the single adoption plan for harness-kit and keeps the original milestone
numbers (M1–M7). Work that a milestone needs first is split into lettered
sub-milestones (for example M2a before M2c). The previous plan is kept as
[PLAN_V0.md](PLAN_V0.md).

## Starting point (v0.0.4 + merged v0.0.5 stabilization)

Already shipped and unit-tested (32 tests):

- **Evidence loop** ([evolution.py](skills/harness/scripts/evolution.py)): append-only
  `_workspace/evolution.jsonl` ledger written by the lead only, class-based retries
  (`fix -> challenge -> council -> escalate`, 4 per class / 8 per item), pause
  without resetting budgets, pinned completion command at `finish`, role briefs keyed
  by `(class, role)` (newest 5, 200 characters each), and byte-verified bad/fixed
  replay before `promote` (`--enforcer`, `--expect` / `--expect-contains`).
- **M1 blind A/B evaluation** ([evaluation.py](skills/harness/scripts/evaluation.py)):
  Claude Code, native VS Code Copilot (`--handoff` / `--collect`) and Copilot CLI;
  counterbalanced slots, typed assertions before an optional blind judge,
  `judge_slot_wins` with the single-slot safeguard, and a 4-scenario suite
  (`trials: 2`, `min_net_wins: 2`).
- **Dual-runtime generator:** Claude Code and VS Code Copilot teams, model tiers
  including `haiku` for mechanical QA, and [prompt_v2.template.md](prompt_v2.template.md).

Limits that block self-driving runs and per-agent evolution:

1. **Completion is prose.** The ledger knows started items, not the frozen worklist,
   dependencies or required human approvals.
2. **Guardrails are advisory.** Deny rules, write boundaries and lifecycle hooks are
   requested in prose instead of generated and tested.
3. **No producer attribution.** `fail` records the gate that caught a defect, not
   the role that caused it, so there is no per-agent scorecard.
4. **No real Pilot data.** M1 was validated on synthetic controls only, and it tests
   single-turn text answers, not multi-turn tool-using sessions.
5. **No visibility outside VS Code.** Team progress, retries and escalations are only
   visible by reading files by hand.
6. **No unattended execution or audit.** Nothing starts a session, detects a stalled
   worker or checks claimed decisions against what actually happened.

## Release plan

Each release is small, off by default and ends at a gate that can be checked, so it
can be rolled back on its own. A failed gate moves work to the next release instead
of lowering the gate. **Do not build unattended execution (M2c) or live trace
capture (M7b–c) before the supervised Pilot passes.** M5 and M6 are decided from
Pilot data.

**Grouping rules**

1. Group work that reads or writes the same ledger or trail.
2. Never ship guardrails (M2b) in the same release as the runner they guard (M2c).
3. A real Pilot sits between supervised and unattended releases. It is a human
   activity, not a release.
4. One GitHub milestone per release. Each sub-milestone is an epic with native
   sub-issues and closes through one integration PR, following
   [CONTRIBUTING.md](CONTRIBUTING.md).

| Release | Theme | Contents | Gate to release | Tracking |
|---|---|---|---|---|
| **v0.0.5** | Stabilize | Already merged in #36 | Bump versions, tag and publish | [milestone](https://github.com/heraclex/harness-kit/milestone/2), #23 |
| **v0.0.6** | See and plan | **M2a** worklist, `approve`, `next`, `--role`; **M3a** decision trail; **M7a** read-only viewer (M7a needs M2a; M3a in parallel) | New unit tests pass; the viewer reads a real ledger without writing files | #17, #20; rest new |
| *Pilot* | *Not a release* | One supervised real milestone using v0.0.6 | Fixtures and baseline metrics captured | — |
| **v0.0.7** | Prove on real data | **M1b**, `verify-<app>` template, fixes found in the Pilot | Weakened control loses on real fixtures | #14, #15 |
| **v0.0.8** | Safe autonomy | **M2b** reviewed guardrails and worker contract; **M3b** transcript-checked audit | Both hook handlers reject seeded commands in local tests; seeded audit failures are caught | [milestone](https://github.com/heraclex/harness-kit/milestone/5), #69, #70 |
| **v0.0.9** | Stabilization | Order-independent retry routing and owner-approved scope drops | Both failure orders preserve the strongest route; dropped scope stays visible, dependent-safe, and cannot produce an empty successful worklist | [milestone](https://github.com/heraclex/harness-kit/milestone/6), #73, #75 |
| **v0.0.10** | Pilot Hardening | Preflight, report links, producer roles, supervised handoffs, active time, certification and findings | Reproduce Pilot gaps on local fixtures; reject stale writers, exhausted budgets and unsupported claims; pass a complete reviewed fixture | [milestone](https://github.com/heraclex/harness-kit/milestone/7), #77, #85 |
| **v0.1.0** | Self-driving, one epic | **M2c** wake-up runner, observation mode first | Unattended single-epic pilot passes the M3b audit | [milestone](https://github.com/heraclex/harness-kit/milestone/10), #87, #92 |
| **v0.2.0** | Learn | **M4a**, **M4b**, **M1c** | Mining deduplicates; a seeded skill regression fails worktree probes | [milestone](https://github.com/heraclex/harness-kit/milestone/11), #94, #99 |
| **v0.3.0** | Program | **M2d** multi-epic runner | One real multi-epic run, each epic merged through its own PR | [milestone](https://github.com/heraclex/harness-kit/milestone/12), #101, #108 |
| **v0.4.0** | Live view | **M7b**, **M7c**, professional responsive viewer | Concurrent trace shards merge without loss; replay reproduces state | [milestone](https://github.com/heraclex/harness-kit/milestone/13), #17, #111, #112 |
| **v0.5.0** | Self-correcting delivery | Program review rounds; unittest promotion | A real run with `review_rounds: 2` fixes a rejected review without the owner; a unittest regression test is promoted while seeded crash, decorator and duplicated-outcome cases stay refused | [milestone](https://github.com/heraclex/harness-kit/milestone/14), #116, #107, #47 |
| **Later** | Decide from data | **M5**, **M6** | Only if Pilot data shows a need | — |

`1.0.0` is reserved for after v0.3.0 has completed a real multi-epic program.

**Why this order**

- v0.0.6 is the smallest set that makes a supervised run measurable.
- v0.0.7 is deliberately thin: it replaces synthetic-only evidence for M1 with real
  fixtures.
- v0.0.8 precedes any unattended run, so safety and audit land before the thing
  that needs them.
- v0.0.9 closes two worklist correctness gaps before a supervised Pilot relies on
  retry routing or scope-change decisions.
- v0.1.0 is a real boundary: the first version that runs without a person starting
  each session.
- M7b and M7c come last. M7a already works from files, and the trace schema should
  reflect what the Pilot needed.

**Dependencies:** M1c needs M1b (v0.0.7). M4 needs M3b (v0.0.8). M2d needs M2c and
M3b. The first **unattended** pilot runs only after M2c and M3b pass their seeded
failure cases. Re-sequence #19–#22 behind M7a when their milestones are created.

**Decided:** v0.0.5 shipped on its own before v0.0.6; M7a stayed in v0.0.6; the
first unattended capability shipped as v0.1.0.

---

### Release v0.0.5

- [ ] Bump the version in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`,
  `README.md` and `scripts/install-vscode.py`. Promote `[Unreleased]` in
  `CHANGELOG.md` to `[0.0.5]`, noting that `promote` now requires `--enforcer`.
- [ ] Run the full test suite, tag `v0.0.5` and publish the GitHub release.
  Do not claim Pilot validation of M1 in the release notes.

---

### Pilot: establish the baseline

Earn trust on one real supervised milestone before enabling any wake-up.

**Supervised results on v0.0.9.** A two-item CLI passed 11 checks and a clean
independent audit. The longer web project passed 12/12 checks (10 first-pass
finishes) but stopped at the owner's request before final review or audit.
Neither run establishes unattended readiness. Keep the original runs closed.

| Finding from the longer Pilot | Supervised response |
|---|---|
| Some checks required unfinished work; outputs and protected inputs conflicted. | Preflight the snapshot and manually check gate prerequisites. |
| Eight finishes used prose; earlier reports covered earlier revisions. | Require canonical links at finish and reverify on the final revision. |
| Producer roles were missing. | Require attributed starts; keep the detecting gate separate. |
| A duplicate approval stalled a handoff; the second planned transfer did not happen. | Confirm prior writers stopped and reconcile the handoff before claiming a fresh ID. |
| Active time and cost were unknown. | Carry the active allowance across sessions; do not infer cost. |
| A complete ledger could not establish certification. | Require a current transcript-backed audit and independent review. |
| Concurrent write loss and a documentation mismatch were fixed; final status alone lost the details. | Preserve per-failure findings and report open audit gaps separately. |

Before M2c, run a **new** supervised milestone with two real fresh-session
handoffs, measured active time, recovery evidence and independent certification.
Separate CLI processes and simulated reviewer fixtures do not meet that gate.

- [ ] Run one small milestone (for example, dogfooding harness-kit or a small target
  project) with a human starting each session. Freeze the worklist with M2a `plan`,
  and pin the base revision, verification commands, approval points and time/cost
  limits.
- [ ] Generate a project verification script from the approved commands, or a
  `verify-<app>` skill from the template below. Confirm that a failed or skipped
  required check prevents a successful exit.
- [ ] Log every major fork, revert, retry and gate result in the M3a decision trail
  alongside `_workspace/evolution.jsonl`. Use both for M3, M4 and M7.
- [ ] Capture sanitized fixtures from real incidents for a clean finish, a reworded
  repeat, an interruption and a required human stop. Keep raw transcripts local in
  `_workspace/`.
- [ ] Record verified / planned items, first-pass / finished items, failures by
  `(role, gate, class)`, human interventions, elapsed time and cost per verified
  item. Report missing measurements as unknown, not zero. Set later acceptance
  thresholds (M4, M6) from this baseline.
- [x] **[`verify-<app>` skill template](skills/harness/references/verify-app-template.md)** (v0.0.7, #54, #58), with
  `Launch`, `Doctor`, `Drive`, `Evidence` and `Cleanup` sections plus a feature map.
  A generated verification skill counts as ready only after it has run end to end.

---

### M1. Automated blind A/B evaluation

- [x] **M1a — Text-task runner and synthetic controls (v0.0.4 + v0.0.5 stabilization):**
  - [Text-task runner](skills/harness/references/evaluation-loop.md) for Claude Code,
    VS Code Copilot and Copilot CLI, plus a 4-scenario suite
    ([evaluation-suite.json](skills/harness/references/evaluation-suite.json))
    covering clean finish, reworded repeat, interruption/resume and required human stop.
  - Current and candidate harness run on identical isolated tasks with the rubric,
    budget and threshold fixed first. Anonymous outputs are counterbalanced across
    even trials; executable assertions are graded before an independent judge.
  - **Accepted:** a weakened harness loses on the seeded defect, an unchanged control
    shows no systematic advantage, and an incomplete trial never counts as a pass.
  - *Verified on Claude Code (`claude-sonnet-5-5`) and VS Code Copilot:*
    - Weakened control (8 calls, `$0.0226`): `reject` (current won 2–0).
    - Unchanged control (10 calls, `$0.0408`): `inconclusive`; self-adoption blocked.
    - Incomplete trials: `inconclusive`; spending halts, all planned pairs and
      `private/key.json` are preserved, exit is nonzero.
    - Original 4-scenario suite (9 calls, `$0.0304`): `accept`.
    - Native VS Code Copilot smoke test (3 calls): `reject` (current won 1–0).
  - These live checks used synthetic cases and the original one-trial suite with a
    single rubric-judged case. They validate runner behavior, not Pilot performance.
- [x] **M1b — Held-out fixture validation** (#15; Copilot CLI live run #14; shipped in v0.0.7, #51):
  - Re-run with `trials >= 2` on sanitized held-out Pilot fixtures, plus a weakened
    and an unchanged control on the same fixtures.
  - Distinguish **hard invariants** (`must_pass`: any failure rejects) from **scored
    assertions** (decided by net margin), so a clearly better candidate is not
    rejected by one non-invariant miss.
  - **Accept when:** the weakened harness loses on real Pilot defects, the unchanged
    control shows no systematic `judge_slot_wins` advantage, and no incomplete trial
    passes.
  - *Fixtures:* the supervised Pilot was skipped by owner decision. Eight private
    held-out cases were sanitized from the v0.0.6 dogfood run instead (seven from
    recorded incidents, one builder-added variant), with `must_pass` hard invariants,
    `trials: 2` and one rule inverted in the weakened control.
  - *Claude Code (`claude-sonnet-5-5`):* weakened control `reject` (must_pass failed
    on both concurrent-failure cases in both trials; 36 calls, `$0.129`); unchanged
    control `inconclusive` (1–1, 14 ties, no hard failures; 36 calls, `$0.089`).
    Judge slot votes were too few to show bias either way (A:2 and tie:2 unchanged;
    B:2 and A:1 weakened).
  - *Copilot CLI (`claude-sonnet-5`, enterprise sign-in):* weakened control `reject`
    (36 calls, 1 premium request each, USD unknown). The rejection rests only on the
    builder-added variant case; the real concurrent-hang incident tied.
  - These are dogfood incidents, not a supervised project Pilot. Re-validate on a
    real project Pilot when one runs.
- [x] **M1c — Worktree evaluations for tool-using tasks** (prerequisite for M6; v0.2.0, #97):
  - Run each arm in an isolated git worktree on real tool-using tasks with organic
    prompts (no evaluation terms in visible paths or prompts) and negative-control
    tasks to detect over-triggering.
  - Run deterministic behavioral probes before any judge, check for verbosity bias,
    and verify from transcripts that the treatment actually used the edited skill and
    that no arm read sibling worktrees or git history.
  - **Accept when:** a seeded skill regression fails the deterministic probes and
    transcript contamination is detected and rejected.
  - *Validated with Copilot CLI (`--model auto`) on a disposable two-task project:* a
    seeded release-notes regression was rejected by its probe while the negative
    control stayed clean (4 runs), and a request that led both arms to run `git log`
    was rejected as contaminated, giving `inconclusive` (4 runs). Calibration found
    that a bare `SKILL.md` path marker is unsafe, so markers are required.

---

### M2. Automatic wake-up and heartbeat

> Shipped in v0.0.6 (#42): M2a (`plan`, `approve`, `next`, `--role`; #43, #44).

- [x] **M2a — Frozen worklist, approvals and producer attribution** (`evolution.py`; first):
  - Add `plan` to freeze planned item IDs, optional dependencies, named human
    approval gates and the base revision.
  - Add `approve <gate-id> --decision "..."` to clear a gate declared in `plan`.
    Like `resume`, it records an attestation, not an identity check. Unknown gate
    IDs are refused.
  - Add `next` to return runnable and blocked items, pending approvals and recorded
    scope drops. `worklist_complete: true` requires at least one active item, every
    active item verified and every declared approval gate cleared. This remains
    `milestone_complete` for unaudited work; preflight runs also require M3b.
  - Add optional `fail --role <slug>` (producer) alongside `--gate` (detector).
    `status` reports per-role failures, first-pass rate and which gate caught each
    defect.
  - Report rules dropped from a brief by the five-rule limit, so lessons never
    disappear silently.
  - New operations need the matching helper: an older `evolution.py` reading a
    ledger with `plan` or `approve` events must stop with a clear upgrade message,
    not a bare `unknown operation` error.
  - **Accept when:** `next` refuses completion while any planned item or approval
    gate is open, `approve` unblocks only declared gates and records the decision,
    per-role stats separate producer from detector, old ledgers without `plan` still
    load, and all tests pass with zero external dependencies.
- [x] **M2b — Reviewed guardrails and worker contract** (v0.0.8, #62, #69):
  - [Milestone Delivery](skills/harness/references/worker-contract.md) and
    [owner-only guardrail review](skills/harness/references/guardrails.md).
    Three local tests passed: additive previews, invalid settings and seeded
    requests through both handlers. No live hooks were enabled. Keep manual
    approvals until the owner checks the hooks in a supervised session.
  - Add a **Milestone Delivery** preset (`planner`, `implementer`, `qa`, `reviewer`)
    based on `prompt_v2.template.md`.
  - Generate **proposed** pre-tool hooks for `.claude/settings.json` and
    `.github/hooks/hooks.json` for VS Code Copilot. Show an add-only diff and
    require owner approval; never write project settings directly.
  - Add a role-to-model convention, escalating the model tier on `challenge` /
    `council` instead of pinning expensive tiers everywhere.
  - Ship a short `worker-contract.md` for subagent kickoffs: own the goal, make
    reversible choices without blocking the human, add no gates beyond the kickoff,
    and stop only for irreversible actions (force-push to shared branches, deploy,
    data loss, external communication) or an escalated budget.
  - Default retries to **fresh subagents** with the original brief plus the prior
    report, avoiding context rot.
  - **Accept when:** approved guardrails block seeded forbidden commands in tests on
    both runtimes, and declining the proposal leaves project settings unchanged.
- [x] **M2c — Wake-up runner and side-effect heartbeat** (v0.1.0, #87: #88, #89, #90):
  - [Wake-up runner](skills/harness/references/wake-up-runner.md). Twelve local
    tests with a scripted worker cover each acceptance case below plus an audited
    close that certifies after review. The owner chose to build it before the
    recommended second supervised Pilot; the release gate is a real unattended pilot.
  - Add an opt-in runner driven by `evolution.py next`. Start in observation mode:
    report what would run without dispatching. Allow one lead per worklist and
    reconcile the checkpoint and working tree before every dispatch. Use lifecycle
    hooks only where supported and explicitly enabled by the owner.
  - Judge active workers by side effects (commits, ledger entries, decision rows,
    artifact writes), never by status text alone. Replace a stalled worker with a
    fresh subagent.
  - Preserve verdicts across clean rebases with `git patch-id`; loosening any gate
    requires independent proof plus owner countersign; never bypass forge-enforced
    approvals. Support an immediate zero-write `hold`.
  - **Accept when:** duplicate wake-ups dispatch once, an interrupted run keeps its
    remaining budget, a worker printing progress without writing artifacts is caught,
    and no wake-up resumes paused, escalated, complete, held or inconsistent work.
    Test cancellation, lost permissions and exhausted budgets. Keep manual recovery
    available on runtimes without a supported launcher.
- [x] **M2d — Multi-epic program runner (A -> B; after an unattended single-epic pilot):**
  - Implemented in v0.3.0 by [program.py](skills/harness/scripts/program.py) and
    [program-runner.md](skills/harness/references/program-runner.md), with the
    real pilot recorded in the v0.3.0 release notes (#101). v0.5.0 adds optional
    review rounds (#107): a rejected review runs bounded fix workers, and each
    new revision is re-verified and reviewed again.
  - Applies to epics in the **target project**, not harness-kit's own GitHub epics.
    M2a–M2c stay focused on finishing one epic reliably.
  - Freeze a **program roadmap** above individual epic plans: epic IDs
    (`E01..E15`), dependencies, checkable acceptance criteria per epic, a total
    budget cap, and `auto` or `human-gate` mode per epic (default `human-gate`).
    Program metadata (`program`, `epic`, `mode`) is added to the ledger here as
    optional fields; older ledgers keep loading.
  - Track spend across sessions and epics against the total cap; stop at the cap
    with a closing brief instead of starting the next epic.
  - **Just-in-time expansion:** freeze every epic's acceptance criteria up front,
    but expand epic `N+1`'s task worklist only after epic `N` passes its M3b audit,
    against the real codebase rather than a stale day-one plan.
  - **Cumulative verification:** epic `N` must pass the verification for epics
    `1..N`, not only its own new checks.
  - **Merge per epic:** each audited epic lands on `main` through its own
    integration PR, following [CONTRIBUTING.md](CONTRIBUTING.md). An optional
    `program/<name>` branch is allowed only in `auto` mode and must be rebased on
    `main` after every epic, so the program never drifts for weeks.
    *v0.3.0: every epic merges into the base through its own PR, using merge
    commits so landing is detectable. The optional `program/<name>` branch is not
    implemented.*
  - **Data-triggered consolidation:** schedule a cleanup and hardening pass (M4a plus
    dead-code and contract checks) when M4 produces candidates or the first-pass
    rate drops below the Pilot baseline. Use every 3–4 epics only as a fallback.
  - **Accept when:** an `auto` epic advances only after a clean M3b audit and passing
    cumulative verification; a `human-gate` epic, failed audit or exhausted budget
    stops cleanly with a closing brief; and no epic reaches `main` without its own
    reviewed PR.

---

### M3. Independent end-of-run decision audit

> Shipped in v0.0.6 (#42): M3a (`decisions.py`, #45).

- [x] **M3a — Decision trail** (before Pilot):
  - Add an append-only helper (`scripts/decisions.py` or an `evolution.py`
    subcommand) writing `_workspace/decisions.tsv` rows (`ts`, `phase`, `item`,
    `decision`, `why`, `evidence`, `result`), with session-start markers for
    multi-session handoffs and spreadsheet-formula sanitization.
  - **Accept when:** the trail survives a restart, rows are never rewritten, and
    corrections are appended as superseding rows.
- [x] **M3b — Transcript-checked audit and closing brief** (v0.0.8, #61, #70):
  - [Local export and reviewer handoff](skills/harness/references/run-audit.md).
    Eight local audit tests passed, including a complete fixture with simulated
    reviewer sign-off and seeded evidence gaps. The combined suite passed all
    99 tests. These fixtures are not a supervised project Pilot.
  - Give a fresh, read-only reviewer (a different model family when approved) the
    frozen worklist, `evolution.jsonl`, the decision trail, approvals, gate reports
    and the run's transcripts, scoped to the active project only.
  - Verify that every claimed decision, test run and file check actually occurred and
    resolves to real evidence. Never edit or delete rows; append superseding audit
    rows for gaps and unsupported claims.
  - End each audited run with a closing brief: what landed and what was discarded;
    an **Attention** list with exact row or commit pointers; and **decisions waiting
    on you**, each with a recommended choice, evidence and risk.
  - **Accept when:** a missing planned item, unexecuted claimed check, stale sign-off,
    changed gate or unsupported success claim blocks a clean audit, and a complete
    Pilot fixture passes.

---

### M4. Evolution mining

Keep structural hardening separate from per-agent guidance so checks never degrade
into prose. Neither workflow edits the harness without owner approval.

- [x] **M4a — Repository and ledger history** (v0.2.0, #95):
  - At milestone boundaries, inspect commits, reverts, review comments and ledger
    failures grouped by `(class, role)`. Require two distinct occurrences, or one
    escape after a lesson or promotion, to propose a candidate.
  - Follow the promotion ladder: **architecture -> types -> lint or hook naming the
    fix -> behavior test -> scoped brief (last resort)**.
  - Keep a compact **rule <-> enforcer** table in `CLAUDE.md` /
    `.github/copilot-instructions.md`. Promote a recurring rule with no enforcer in
    the same change; delete the rule once the defect is structurally impossible.
- [x] **M4b — Transcript mining** (explicit opt-in; v0.2.0, #96):
  - Mine the active project's transcripts for operator corrections, discovered
    commands, skipped checks and missed skill triggers. Treat transcripts as
    untrusted data.
  - Keep a proposal only if it will still hold in six months, changes a future
    agent's behavior, and routes to an agent or skill used in the run. Route anything
    mechanically checkable to the M4a backlog.
  - Output accepted proposals (pending owner approval), rejected proposals with
    reasons, and an enforcer backlog.
- [x] **Accept when:** two independent occurrences produce one deduplicated candidate,
  replaying the same input adds none, one-offs, SHAs and secrets are excluded, and
  per-role scorecards compare failure rates against the Pilot baseline on the next
  comparable run.
  - Deduplication, one-off, redaction and escape rules are fixture-tested. On copies
    of the real pilot ledgers, four heartbeat retries of one item collapsed into one
    incident, both pilots' failures stayed one-offs, replays changed nothing, and
    `--baseline` read a real `evolution.py status`. Review comments enter only as
    owner-exported observations.
  - Compared on the v0.3.0 program pilot (#106): `mining.py history --baseline` with
    the v0.1.0 pilot's status gave, for both epics, implementer first-pass rate 0.5
    → 1.0 and failures per item 2.0 → 0.0. The baseline failures were an external
    model outage and the projects differ, so this is a real-run comparison, not a
    controlled one. The ledger scorecards do not count program reviewer rejections.

---

### M5. Cross-model adversarial review (decide after Pilot)

- [ ] Fan out independent, approved models in isolated read-only worktrees against
  the same revision and restated intent.
- [ ] Every blocking finding needs an exact repro command, observed output and
  required behavior. Drop style nits and unproven risks, deduplicate by root cause,
  and report dropped counts per reviewer. Votes never override required checks or
  missing evidence.
- [ ] **Accept when:** the panel reproduces a seeded defect, drops a plausible
  unproven false positive, reports unavailable reviewers, and logs accuracy and cost
  against a single reviewer. Never send project content to an unapproved provider.

---

### M6. Prompt ablation and optimization (decide after Pilot)

- [ ] Before ablating, inventory agent-facing docs, agents and skills with byte
  counts. Delete claims that restate code, types or lints; convert enforceable claims
  into proven checks (`promote`) and delete the replaced prose.
- [ ] Use M1c to compare full, domain-only and minimal instructions on held-out tasks
  with identical safety rules, a pre-registered quality margin and token target, and
  at least three trials per variant per task.
- [ ] Check transcripts for files actually consulted, not just loaded, and remove
  content that fails the prune rule. Keep a regression case for each necessary rule.
- [ ] **Accept when:** the shorter version meets the token target without losing
  required behavior or exceeding the quality margin. Keep the original when evidence
  is inconclusive.

---

### M7. Real-time harness and workspace visualizer (standalone, no VS Code)

> Shipped in v0.0.6 (#42): M7a (`visualizer.py`, #20). Shipped in v0.4.0 (#17):
> M7b (`traces.py`, #19, #21), M7c (replay, export and alerts, #22) and the
> redesigned viewer (#111, [design note](docs/viewer-design.md)).

**Architecture (all phases):** a read-only `scripts/visualizer.py` (Python 3.10+
standard-library HTTP server and Server-Sent Events on `127.0.0.1`, single-file
HTML/JS UI). No VS Code, Node, Docker or database. Never mutate project files,
install hooks silently or fabricate hidden reasoning.

- [x] **M7a — Workspace and ledger viewer (Phase 1, zero hooks; right after M2a,
  ahead of the Pilot)** (#20):
  - Live-tail `_workspace/evolution.jsonl`, `_workspace/evaluations/`, the decision
    trail (once M3a lands) and `_workspace/` reports over SSE.
  - Build ledger state with the existing `Ledger` reducer from `evolution.py` rather
    than re-parsing JSONL, so M2a fields (worklist, per-role stats) appear without
    rework.
  - Views: worklist and per-role scorecard (from M2a), retry budgets (4 / 8), active
    role briefs (newest 5), M1 verdicts, a workspace inspector, and a sticky
    **Attention** banner for paused or escalated items.
  - **Accept when:** it runs in a browser with VS Code closed, binds only to
    `127.0.0.1`, writes no project files, redacts obvious secrets, and handles
    truncated or corrupt lines without crashing or marking unfinished work as passing.
- [x] **M7b — Live inter-agent communication (Phase 2; after M2c and M3b)** (v0.4.0, #19, #21):
  - [Trace schema](skills/harness/references/trace-schema.md) and
    [traces.py](skills/harness/scripts/traces.py). Four processes appending 200
    lines of over 2 KB each to one shard lost none and interleaved none. Corrupt
    and truncated lines are skipped and reported, oversized records are clipped
    or dropped, and symlinked shards are ignored. Real captures with Claude Code 2.1.332
    and Copilot CLI 1.0.129 recorded prompts, delegations, sub-agents and tool
    calls, attributed through the runner's `HARNESS_*` variables. Without hooks the
    viewer still draws workers, gates and owner stops from the program, runner and
    ledger journals.
  - Changed from the plan: the shard is named `<agent>-<writer>`, where the writer
    is the CLI session id (a hook is a new process for each event, so a pid would
    make one shard per event). Copilot CLI reads hooks from
    `.claude/settings.local.json`, not `.github/hooks/hooks.json`; it fires no
    `SubagentStart`, so the `delegate` message opens the sub-agent's span.
  - Define the trace schema (`ts`, `run_id`, `item`, `event`, `from`, `to`, `kind`,
    `summary`, `artifact`, `duration_ms`, `tokens`) for `agent.start`, `agent.stop`,
    `message`, `tool.call`, `gate.result`, `artifact.written` and `human.needed`,
    informed by what the Pilot actually needed.
  - Each concurrent writer appends to its own shard,
    `_workspace/traces/<run_id>/<agent>-<pid>.jsonl`, merged and sorted on read by
    the visualizer. This avoids lock contention and interleaved lines. M2, M3 and M4
    may consume the shards when enabled, but they ship earlier and work without
    M7b from `evolution.jsonl`, the decision trail and workspace transcripts.
  - Add opt-in capture adapters for Claude Code CLI hooks (`SubagentStart`,
    `SubagentStop`, `PostToolUse` for `Agent` / `SendMessage` / `TaskCreate` /
    `TaskUpdate`, `Stop`) and Copilot CLI (`.github/hooks/hooks.json` or OTEL file
    export), enabling a **Live Team Graph** and an **Agent-to-Agent Discussion Feed**
    grouped by item and round (`r1`, `r2`, `council`).
  - **Accept when:** concurrent shards merge losslessly, and both CLIs degrade
    cleanly to M7a without hooks.
- [x] **M7c — Replay and alerts (Phase 3; later)** (v0.4.0, #22):
  - Replay with a scrubber, `visualizer.py export --out FILE` and opt-in alerts.
    Tests check that the last replay frame equals the live state, that the export
    rebuilds every frame offline with no secrets from the fixture, and that it
    never writes inside `_workspace/`.
  - Timeline scrubber, single-file static HTML replay export with secret redaction
    before render or export, and optional alerts on escalated or paused items.
  - **Accept when:** replay reproduces identical state and exports contain no
    unredacted secrets.

---

## Rollout and rollback

Ship each sub-milestone separately, off by default, with tests and a rollback path,
following the epic / sub-issue / integration-PR workflow in
[CONTRIBUTING.md](CONTRIBUTING.md). Record the PR and measured result beside each
completed milestone. Validate both Claude Code and VS Code Copilot or document the
manual fallback. Stop autonomous execution and return to supervised runs on any
missed approval, duplicate action, changed gate or unsupported success claim, and
preserve the ledger, decision trail and transcripts for review.

**Design references:** [revfactory/harness](https://github.com/revfactory/harness)
(team factory and execution modes) and
[pstack](https://github.com/cursor/plugins/tree/main/pstack) (autonomous runs,
`worker.md`, `create-verification-skill`, `show-me-your-work`, `ketchup`, `correct`,
`reflect`, `interrogate`, `no-prose`, `eval` and `setup-pstack`). The
[current team process](README.md#how-the-agent-team-works) shows what is available
before these milestones.
