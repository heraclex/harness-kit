# Program runner (M2d)

Use this only after the owner opts in to delivering **several epics** of one target
project without a session per epic. The program runner sits above the
[wake-up runner](wake-up-runner.md). For each epic, in roadmap order, it:

1. creates the epic's branch from the current base;
2. plans the work against the real code;
3. delivers it with `runner.py`;
4. verifies every epic so far;
5. certifies it with the [M3b audit](run-audit.md) and an independent reviewer;
6. archives the epic's state and opens a pull request.

Only `auto` epics are merged by the program, and only through the owner's merge
command. Every stop ends with a closing brief.

The program never pushes the base branch. It pushes only `epic/<id>` branches. No
epic reaches the base without its own certified, reviewed pull request.

Like the runner, it is not a sandbox: the launcher flags you approve decide what a
worker may do.

Keep [program.py](../scripts/program.py) with matching `runner.py`,
`evolution.py`, `decisions.py`, `audit.py`, `mining.py` and `visualizer.py` (which
`mining.py` imports, with its `traces.py` and `redaction.py`) in project
`scripts/`. `freeze` and `wake` refuse a partial install before anything runs.

Requirements:
- a POSIX host with file locking;
- Python 3.10+;
- a git repository with `_workspace/` ignored and a remote for pull requests.

Run it from the project root.

## Set up

1. Commit the owner's acceptance commands and every file they read to the base
   branch. These are the **gate files**: workers may never plan or edit them, and
   any change stops the program.
2. Write `_workspace/program/roadmap.json`. Unknown keys are refused.
3. Run `program.py freeze`. It validates the roadmap, requires every gate file to be
   tracked, and pins the roadmap and the gate hashes in
   `_workspace/program/journal.jsonl`.

```json
{
  "program": "shop",
  "base": "main",
  "remote": "origin",
  "budget_seconds": 28800,
  "launcher": ["copilot", "-p", "{prompt}", "--model", "auto", "--allow-all-tools",
               "--no-ask-user", "--deny-tool", "shell(git push)", "-s"],
  "publish": ["gh", "pr", "create", "--base", "{base}", "--head", "{branch}",
              "--title", "{title}", "--body-file", "{body}"],
  "merge": ["gh", "pr", "merge", "{url}", "--merge", "--match-head-commit", "{revision}"],
  "runner": {"stages": ["implementer", "qa"], "stall_seconds": 600},
  "consolidation": {"every": 3, "first_pass_floor": 0.6},
  "epics": [
    {"id": "E01", "title": "Catalog", "goal": "Owner-written goal and constraints.",
     "accept": [["python3", "acceptance/e01.py"]],
     "gate_files": ["acceptance/e01.py"], "mode": "human-gate"},
    {"id": "E02", "title": "Checkout", "goal": "...", "needs": ["E01"],
     "accept": [["python3", "acceptance/e02.py"]],
     "gate_files": ["acceptance/e02.py"], "mode": "auto"}
  ]
}
```

### Roadmap keys

| Key | Meaning |
|---|---|
| `program` | Lowercase slug, recorded in every epic's ledger. |
| `base`, `remote` | The branch that epics merge into, and the remote that hosts it. Neither can change after freeze. |
| `budget_seconds` | Total active time for the whole program: worker time plus every epic's ledger session time. |
| `launcher` | The worker argv, as in the [runner](wake-up-runner.md). `{prompt}` must be one whole argument, exactly once. Pin the model. |
| `publish` | Argv that opens the pull request. The **last line** of its stdout is recorded as the PR URL. |
| `merge` | Argv used only for `auto` epics, and required if any epic is `auto`. Use merge commits; never add flags that bypass required reviews or checks. |
| `runner` | Optional runner settings: `stages`, `stall_seconds`, `poll_seconds`, `worker_timeout_seconds`, `route_args`. |
| `consolidation` | `every` (fallback interval in epics, default 3) and `first_pass_floor` (0–1, or omitted). |

The placeholders `{remote}`, `{base}`, `{branch}`, `{title}`, `{body}` (the PR
body file), `{epic}`, `{program}`, `{revision}` and `{url}` (merge only) are
replaced inside each argument.

### Epic keys

| Key | Meaning |
|---|---|
| `id` | `E01`..`E99`, listed in delivery order. |
| `title`, `goal` | Owner-written. Given to the planner, the workers and the reviewer. |
| `accept` | Non-empty list of argv commands. They are run for this epic and for every later epic. |
| `gate_files` | Every project file that the `accept` commands read. They must be tracked at freeze. |
| `needs` | Earlier epics only; delivery stays sequential. |
| `mode` | `human-gate` (default) waits for the owner to merge; `auto` merges through `merge`. |
| `items` | Optional inline plan. Omit it to plan just in time. |

### Items

Each item has:
- `id` (a short name);
- `brief`;
- `check` (an argv that exits 0 only when the item is done);
- `files` (the outputs it must produce);
- optional `needs` (other items of the same epic).

An epic has 1–20 items. Item outputs can never be gate files.

### Changing the roadmap

`freeze --decision TEXT` re-pins a changed roadmap. Epics that have started keep
their definitions and their order. Epics not yet started may change, be added or be
removed.

Gate files are pinned too. While an epic is in progress, no gate file of a started
epic can change: the epic's audit plan and branch carry those hashes. Between
epics, when every started epic is merged, the owner may change a merged epic's gate
on the base (for example, tightening it while reviewing its pull request) and
re-pin it with `freeze --decision`. Later epics then run the new gate in their
cumulative verification.

## Commands

```sh
python3 scripts/program.py freeze [--decision TEXT]     # validate and pin the roadmap
python3 scripts/program.py status                       # epics, phases, budget; writes nothing
python3 scripts/program.py wake                         # advance until complete or stopped
python3 scripts/program.py hold --reason "owner review" # stop the program and the runner
python3 scripts/program.py acknowledge --decision TEXT  # record the consolidation pass
python3 scripts/program.py retry --decision TEXT        # run a failed planner, reviewer or publish again
```

`wake` is safe to call repeatedly from cron, launchd or CI:
- A second wake while one is running returns `busy` with exit 0.
- A hold (`_workspace/program/HOLD`, the runner's `HOLD` file or
  `HARNESS_RUNNER_HOLD`) reads and writes nothing. A hold set during a worker ends
  that worker at the next poll. `hold` writes both files; delete both to release
  it.
- A wake that ends with the same stop as the previous one writes nothing.
- A wake that is still waiting on the owner does not pay for another planner or
  reviewer.
- A planner or reviewer that times out, writes no JSON report or changes the
  repository is paid for once. Later wakes repeat its stop until the owner acts:
  - writes the plan file;
  - commits a new revision (for a reviewer);
  - runs `retry --decision`;
  - or re-freezes.
- A planner or reviewer never starts on a dirty tree.

## What one wake does

The wake loops over the first epic that is not merged and advances it step by step:

1. **Start.**
   - Refuses if any of these hold:
     - consolidation is due and not acknowledged;
     - the budget is spent;
     - the tree is dirty;
     - `_workspace/` still holds runner state.
   - Fetches `remote/base` and checks out `epic/<id>` at its tip, so the epic
     sees every merged epic before it.
   - Checks the gate hashes of epics `1..N`.
2. **Expand just in time.** It takes the plan from one of three sources:
   - the inline `items`;
   - an owner-written `_workspace/program/<id>/plan.json`;
   - a read-only **planner** worker, which reads the code as it now is and writes
     that file.

   An invalid plan stops for the owner. Fix the file, or delete it to plan again.
3. **Prepare.**
   - Writes the audited plan to `_workspace/audit/plan.json`. Item ids are
     `<epic>-<item>`, and the gate files of epics `1..N` are pinned.
   - Records `evolution.py plan` with `--program`, `--epic` and `--mode` metadata,
     and pins the plan with `preflight`.
   - Writes one task brief per item, and `_workspace/runner.json`. The runner's
     budget is what the program has left, and every frozen gate file is
     protected.
4. **Deliver.**
   - Runs `runner.py wake`. Any result other than `complete` stops the program
     with the runner's reason.
   - Refuses a revision that commits harness state (`_workspace/` ledger, runner,
     audit, task or worker-report files): archiving would move tracked files and
     land them on the base. Untrack them with `git rm -r --cached`, commit, then
     wake. Workers are told never to commit under `_workspace/`.
   - **Cumulative verification:** runs the `accept` commands of epics `1..N` on
     the final revision. Their logs go to `_workspace/program/<id>/accept/`. Any
     failure stops for the owner.
   - Runs the M3b audit. If only the reviewer sign-off is missing, a read-only
     **reviewer** worker checks the originals. On approval, the program writes
     `review.json` with the audit's evidence seal and audits again.
   - Anything else stops with `audit-blocked`, and a rejection stops with
     `review-rejected`.
   - The epic is certified only when the audit is clean.
5. **Archive.**
   - Runs `mining.py history --since <epic base>` before anything moves.
   - Moves the ledger, decision trail, runner state, audit packet, briefs and
     worker reports to `_workspace/program/<id>/state/`.
   - Records the epic's active time, first-pass rate and per-role scorecards.
6. **Publish.**
   - If the certified revision is already on `remote/base`, the publish is recorded
     without a URL and the gate records the merge.
   - Otherwise it pushes the certified revision to `epic/<id>`, journals a
     `publish-request`, and runs `publish` with a PR body
     (`_workspace/program/<id>/pr.md`). The body records:
     - the cumulative acceptance;
     - the audit seal;
     - the reviewer's summary;
     - the scorecard.
   - A publish that failed, timed out or was interrupted is **never re-run
     blindly**, because a pull request may already exist. Merge that pull request
     with a merge commit and wake, or close it and run `retry --decision`.
   - The publish and merge commands get no terminal input and have 300 s to
     finish.
7. **Gate.**
   - If the certified revision is already on `remote/base`, the epic is merged
     (by the program or by the owner).
   - A `human-gate` epic stops with `waiting`.
   - An `auto` epic runs `merge` only if the remote `epic/<id>` branch still
     points at the certified revision. It then confirms the revision reached the
     base.

### Merge commits only

Detection uses `git merge-base --is-ancestor`. A **squash or rebase merge** makes a
new commit, so the program cannot see that the epic landed and keeps waiting. Merge
epic pull requests with a merge commit.

The optional `program/<name>` integration branch from the roadmap is not
implemented. Every epic merges into the base through its own pull request.

## Budget and consolidation

**Spend** is the sum of three parts:
- the planner and reviewer time;
- every archived epic's ledger session time;
- the current epic's session time.

The program stops with `exhausted` before any step that would spend more. A worker
is limited to the smaller of `worker_timeout_seconds` and the budget left. Raise
`budget_seconds` with `freeze --decision`, or end the program. Program workers run
with `HARNESS_RUN_ID=program`, `HARNESS_PARENT=program` and their item, role and
dispatch id, so opt-in hook traces attribute them ([trace schema](trace-schema.md)).

Each epic's ledger freezes its session budget at the runner's first session: the
program budget minus everything spent elsewhere. If the runner exhausts it and the
owner then raises `budget_seconds`, the next wake raises the ledger budget with
`evolution.py budget --decision` before it resumes the runner.

The program never lowers a ledger budget, because the audit seal covers the
ledger. So an epic that is reviewed, rejected and fixed can overrun the program
budget by at most the time its reviewers took.

**Consolidation** is triggered by data. After an epic is archived, a cleanup and
hardening pass falls due if any of these hold:
- mining added or updated candidates;
- the epic's first-pass rate fell below `first_pass_floor`;
- `every` epics have been archived since the last pass (the fallback);
- mining failed.

The current epic still publishes. The next epic does not start until the owner
runs the pass (mining review, dead-code and contract checks) and records it with
`acknowledge --decision`.

## Exit codes and closing briefs

| Result | Exit | Next safe action |
|---|---|---|
| `complete`, `hold`, `busy` | 0 | Read the per-epic briefs, or wake later. |
| `waiting` | 3 | Review the PR and merge it with a merge commit, then wake. |
| `consolidate` | 3 | Run the pass, `acknowledge --decision`, then wake. |
| `exhausted` | 3 | Raise the budget with `freeze --decision`, or stop. |
| `review-rejected` | 3 | Commit fixes on `epic/<id>`, then wake. The new revision is verified, audited and reviewed again. |
| `gate-changed` | 3 | Revert the gate change. Between epics, a changed gate of a merged epic may be re-pinned with `freeze --decision`. |
| `audit-blocked`, `needs-owner`, `paused`, `roadmap-changed`, `inconsistent` | 3 | Read `reason`. Reconcile with `runner.py observe` and `evolution.py status`, then wake. A failed planner, reviewer or publish needs `retry --decision` (or the action named in the reason). |
| `invalid` | 2 | Fix the roadmap or the command. |
| `cancelled` | 128 + signal | Reconcile the paused item, resume it explicitly, then wake. |

Every stop writes `_workspace/program/brief.md` and a copy in
`_workspace/program/<id>/brief.md`. A brief contains:
- the reason and the next step;
- the budget;
- a table of each epic's mode, phase, certified revision and PR;
- any consolidation that is due;
- the reviewer's findings after a rejection.

`_workspace/program/journal.jsonl` is the append-only record of every step.
Worker logs are in `_workspace/program/<id>/logs/`.
