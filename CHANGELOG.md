# Changelog

This project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.5.0] - 2026-12-24

- Add program review rounds (#107). With the optional roadmap setting
  `review_rounds: N` (default 0, unchanged behaviour), a reviewer rejection runs a
  fix worker on `epic/<id>` with the findings as data, under the runner's rules (no
  push, no history rewrite, no gate or `_workspace/` edits, commit and leave the
  tree clean). The new revision is re-verified by the runner, the cumulative
  acceptance and the audit, then reviewed by a fresh reviewer. The program stops
  with `review-rejected` after N paid fix workers, or as soon as a fixer fails,
  breaks a rule or changes nothing; a failed fixer is paid for once, even when the
  owner checks the epic branch out again or resets it. Every round
  is a `fix` record in the journal, listed in the closing brief, the pull request
  body and the viewer's fixer lane.
- Add `evolution.py promote --unittest` (#47). It proves one `unittest.TestCase`
  method through a structured single-test runner: exactly one `AssertionError`
  raised through the test body and matching the expectation on the bad replay,
  exactly one success on the fixed state, and the recorded command must exit 1,
  then 0. Inherited, redefined or non-`wraps` replaced methods and plain pytest
  functions are refused; `functools.wraps` decorators and class-level `mock.patch`
  are accepted. The plain-command traceback guard is unchanged.
- Manage this repository's development environment with uv: add `pyproject.toml`
  and `uv.lock` (no dependencies), ignore `.venv/`, and run the tests with
  `uv run`. The bundled scripts remain standard-library only and need no install.

## [0.4.0] - 2026-12-24

- Redesign the read-only viewer (`visualizer.py`) as a professional, responsive
  agent-team view with no dependencies: a sticky bar with scope picker, system,
  light or dark theme and alerts; key figures; a team graph with an agent list;
  a discussion feed with filters; activity swim lanes; epics and budget; and the
  existing worklist, retry, role, trail, verdict and file panels. It works from
  375 px phones to wide screens, by keyboard and with screen readers, and its color
  tokens meet WCAG AA contrast in both themes (#111,
  [design note](docs/viewer-design.md)).
- Add M7b agent-team traces (`traces.py`, [schema](skills/harness/references/trace-schema.md)).
  The viewer builds the team from the program, runner and ledger journals with no
  setup. `traces.py hooks --write` opts in to Claude Code and Copilot CLI hooks
  that also record prompts, delegations, sub-agents and tool calls. Each writer
  appends to its own shard; reads merge, sort and skip corrupt lines (#19, #21).
- The runner and the program start each worker with `HARNESS_RUN_ID`,
  `HARNESS_ITEM`, `HARNESS_ROLE`, `HARNESS_DISPATCH` and `HARNESS_PARENT`, so hook
  traces name the worker. `_workspace/traces/` does not count as runner progress.
- Add M7c replay and alerts (#22): a scrubber with play, step and speed controls
  over every recorded moment, scoped to the live workspace or an archived epic;
  `visualizer.py export --out FILE` writes one offline, redacted HTML replay
  outside `_workspace/`; opt-in desktop notifications and a tab-title count for
  anything that needs the owner.
- Secret redaction moves to `redaction.py` and also covers OpenAI and Anthropic
  (`sk-`), Slack, GitLab and Google API keys and credentials in URLs.
  `visualizer.py` now imports `traces.py` and `redaction.py`; `program.py` refuses
  an install without them.
- Real-capture fixes found before release: the team graph put every agent outside
  the owner's team in one column, and hook events without an item were grouped
  under "Program".
- Review fixes found before release: a ledger error no longer shows in replay
  frames from before the bad event, and the export follows no symlinks; it is
  written through a private (`0600`) temporary file.

## [0.3.0] - 2026-12-23

- Add the opt-in M2d multi-epic program runner (`program.py`). It is driven by an
  owner-frozen roadmap with a total active-time budget, `auto` or `human-gate`
  epics, and acceptance commands whose files are pinned as gates (#102).
- The program plans each epic just in time, from a read-only planner or an owner
  plan, on a branch cut from the merged base. Each epic must pass the acceptance
  commands of every epic so far (#103).
- Each epic is certified by the M3b audit and an independent read-only reviewer,
  and published as its own pull request. Only `auto` epics are merged, through the
  owner's merge command; the base branch is never pushed. A human gate, a
  rejection, a blocked audit or a spent budget stops with a closing brief, and a
  repeat wake neither writes nor pays again (#104).
- After each epic, the program archives its state, records its scorecards, and
  schedules a consolidation pass when mining finds candidates, the first-pass rate
  falls below a floor, or the fallback interval is reached (#105).
- `evolution.py plan` records optional `--program`, `--epic` and `--mode`
  metadata with the first plan and reports it in `status`. Older ledgers load
  unchanged.
- `evolution.py budget --budget-seconds N --decision TEXT` lets the owner change a
  frozen session budget outside any session. Older helpers refuse ledgers that
  contain it, with an upgrade message.
- Code review fixes, each with a regression test:
  - a planner or reviewer that fails is paid for once until the owner acts
    (`program.py retry --decision`);
  - raising the program budget resumes an epic that the runner exhausted;
  - a publish that did not finish is never re-run blindly, and a pull request the
    owner already merged is detected;
  - a merged epic's gate can be re-pinned between epics.
- Real-pilot fixes, each with a regression test:
  - `freeze` and `wake` refuse a partial install before anything runs; the
    documented install list was missing `visualizer.py`, which `mining.py`
    imports, so archiving lost the epic's scorecards;
  - a revision that commits harness state under `_workspace/` stops before
    acceptance, audit or review, because archiving would move the tracked files
    and dirty the tree; runner workers are told never to commit there.

## [0.2.0] - 2026-12-23

- Add `mining.py history` (M4a): replay the ledger, git reverts and owner-exported
  observations into candidates grouped by class and role. Retries of one item
  count once, replays add nothing, one-offs wait in `pending.json` for a later
  occurrence instead of becoming candidates, evidence is redacted with
  commit hashes removed, escapes after a lesson or promotion skip ahead on the
  enforcement ladder, and `--baseline` compares per-role failure rates (#95).
- Add `mining.py table [--check FILE]` to print the rule <-> enforcer table and
  flag a stale copy or a recurring class enforced only by prose (#95).
- Add opt-in transcript mining (M4b): `transcripts --opt-in` reads this
  project's Claude Code or Copilot CLI logs (skipping files whose recorded
  working directory is missing or elsewhere) as untrusted data for corrections,
  owner-supplied commands, skipped checks and missed skill triggers; `triage`
  keeps only cited, durable, routable proposals and sends checkable ones to the
  enforcer backlog (#96).
- Add worktree evaluations for tool-using tasks (M1c, `worktree_eval.py`): one
  real agent per arm in its own git worktree, organic prompts, negative controls
  for over-triggering, deterministic probes first, calibrated skill-use markers,
  rejection of pairs that read git history or sibling paths, and no agent or
  probe process left running after a timeout or Ctrl-C (#97).

## [0.1.0] - 2026-12-23

- Add the opt-in M2c wake-up runner (`runner.py`): observation mode by default,
  a single-lead lock, pre-dispatch reconciliation and an immediate zero-write
  hold (#88).
- Dispatch fresh workers per stage and judge them by commits and artifacts, not
  printed progress; stalled, timed-out, dirty or report-less attempts become
  recorded failures and the retry is a fresh worker (#89).
- Preserve verdicts across clean rebases with `git patch-id`, refuse changed
  protected gates without an owner rebaseline, and close audited runs with a
  transcript export built from the runner journal (#90).
- Name the cause when a worker exits non-zero with no side effects
  (`worker-exit` with the exit code and last log line), attribute worker-process
  failures to the dispatched role, and keep owner decision lines for active rows
  when the runner re-closes an audited run (#90).
- Pilot: an unattended Copilot run of a two-item audited plan was certified by
  the M3b audit after an independent review; an earlier run was rejected by its
  reviewer and kept as a recorded gap (#87).

## [0.0.10] - 2026-12-23

- Preflight owner-pinned audit plans before dispatch and require attributed starts
  and canonical QA reports for audited completions (#80).
- Add optional supervised lead handoffs and a persistent active-time budget on
  POSIX hosts. No automatic dispatch or process control (#81).
- Separate worklist delivery from independent certification and expose structured
  failure findings. Preflight-enabled `next` returns `milestone_complete: null`
  on delivery; use the current audit for certification. Existing unaudited
  worklists retain their completion behavior (#78).

## [0.0.9] - 2026-12-21

- Make failure routing independent of finding order with per-attempt IDs, while
  retaining evidence-path grouping for legacy ledger events (#56).
- Add explicit owner-approved worklist drops that preserve decision history and
  cannot make an empty plan appear complete (#57).
- Keep dropped scope visible and prevent scope changes from bypassing the pinned
  audit plan. This release does not enable unattended execution.

## [0.0.8] - 2026-12-21

- Add the opt-in transcript-checked audit (#68) and fresh reviewer handoff (#63).
  A pinned plan, local evidence and current review are required for a clean brief.
- Add the opt-in Milestone Delivery preset and worker contract (#66), plus
  proposal-only guardrails for Claude Code and the VS Code Copilot target (#67).
  Settings are never installed by the helper.
- Validate both hook handlers and the audit with local fixtures. No live hooks
  were enabled, no supervised project Pilot ran and no unattended runner ships.

## [0.0.7] - 2026-12-20

- Add optional `must_pass` to M1 cases (#52): hard invariants reject the candidate,
  other `expect` fields are scored and decide a pair before any judge; unchanged
  controls stay `inconclusive` but report `hard_failures`.
- Add the `verify-<app>` template (#54), [verify-app-template.md](skills/harness/references/verify-app-template.md).
- Validate M1b on seven held-out v0.0.6 incidents and one added variant (#15, #14).
  Claude Code rejected the weakened control and found the unchanged control
  inconclusive. Copilot CLI rejected the weakened control only on the added variant.
  The supervised Pilot was skipped; see `PLAN_V1.md`.

## [0.0.6] - 2026-12-20

- Add `evolution.py plan`, `approve` and `next` (#43): a frozen worklist with
  dependencies, human approval gates and add-only amendments; completion requires
  every planned item verified and every gate approved. `start --role` and
  `fail --role` (#44) attribute defects to the producer, with a per-role scorecard
  and dropped brief rules in `status`.
- Add the append-only decision trail `decisions.py` (#45): `add`, `session` and
  `list`, with supersede-only corrections and formula sanitization.
- Add the read-only workspace and ledger viewer `visualizer.py` (#20), bound to
  `127.0.0.1`, with no VS Code requirement.

## [0.0.5] - 2026-12-20

- Run the bundled M1 suite twice per case (up to 18 calls), report judge-only
  slot counts, and narrow identity-leak detection. Repeated trials are inconclusive
  when the candidate needs judge wins to meet the threshold but wins in only one slot.
- Preserve lessons per role and require identical, explicitly named check code
  when promoting an evolution enforcer; support prefixed diagnostics safely.
  **Breaking:** `evolution.py promote` now requires `--enforcer <path>`.
- Clarify model tiers, synthetic M1 results, held-out Pilot validation and M7
  concurrent trace-writer requirements.
- Document the epic, sub-issue, commit and integration PR workflow for contributors.
- Rename `PLAN.md` to `PLAN_V0.md` (kept for reference) and add `PLAN_V1.md`: keep
  milestones M1–M7, split prerequisites into sub-milestones (M2a–M2d, M3a–M3b,
  M4a–M4b, M1b–M1c, M7a–M7c), and add a multi-epic program runner.

## [0.0.4] - 2026-12-20

- Add opt-in M1 blind A/B evaluation (`skills/harness/scripts/evaluation.py`) for
  Claude Code, native VS Code GitHub Copilot subagents, and Copilot CLI, with
  no-spend budget preview, typed assertions, counterbalanced A/B slot ordering,
  position-bias reporting (`slot_wins`), incomplete-trial protection, and local
  evidence packets.
- Add a 4-scenario M1 suite (`skills/harness/references/evaluation-suite.json`)
  covering clean finish, reworded repeat, interruption/resume, and required human stop.
- Add `prompt_v2.template.md` for dual-runtime team generation with the evidence
  loop and M1 evaluation, and refresh `README.md`, `docs/quickstart.md`, and `PLAN.md`.
- Use placeholder paths in the quickstart's local-clone install examples.

## [0.0.3] - 2026-12-17

- Add an opt-in Python helper for long-running teams: local checkpoints, class-based
  retry limits, scoped briefs, completion checks and bad/fixed regression replay.
- Connect generation, QA and evolution across Claude Code and VS Code Copilot.
  Existing teams can still evolve from reports without installing the helper.
- Document the [agent team process](README.md#how-the-agent-team-works) and
  [adoption plan](PLAN_V0.md) for supervised and unattended runs.

## [0.0.2] - 2026-12-02

### Added

- **VS Code GitHub Copilot multi-agent support:**
  - `skills/harness/references/vscode-copilot-adapter.md` mapping `.github/agents/*.agent.md`, `handoffs:`, `.github/skills/`, shared `.agents/skills/`, `.github/prompts/*.prompt.md`, `.github/hooks/hooks.json`, and `.github/copilot-instructions.md`.
  - `adapters/vscode-copilot/agents/harness-architect.agent.md` and starter prompts (`harness.prompt.md`, `evolve.prompt.md`).
  - Zero-dependency `scripts/install-vscode.py` (`--target project|user`, `--dry-run`, `--uninstall`) and unit tests in `tests/test_install_vscode.py`.

### Changed

- Updated `skills/harness/SKILL.md` and `skills/evolve/SKILL.md` to detect and support `claude-code`, `vscode-copilot`, and dual-target (`both`) repositories.
- Updated `README.md`, `docs/quickstart.md`, `.claude-plugin/plugin.json`, and `.claude-plugin/marketplace.json` to `0.0.2`.

## [0.0.1] - 2026-11-30

### Added

- **Initial `v0.0.1` release of `harness-kit`:**
  - `skills/harness/SKILL.md` (7-phase team-architecture factory workflow)
  - `skills/evolve/SKILL.md` (5-phase delta-driven harness evolution workflow)
  - All 9 reference guides under `skills/harness/references/`
  - `README.md`, `CONTRIBUTING.md`, and `docs/quickstart.md`
- **Plugin & self-hosted marketplace manifests** (`.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`) configured for `harness-kit@harness-kit`.
- **Licensing files** (`LICENSE` Apache-2.0 and `NOTICE`).
