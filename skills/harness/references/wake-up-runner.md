# Wake-up runner (M2c)

Use this only after the owner opts in to **unattended** delivery of one frozen
worklist. The runner starts fresh worker sessions, judges them by side effects and
records every outcome through the [evidence loop](evolution-loop.md). It is off by
default, never pushes, merges, publishes, approves gates or resumes stopped work,
and holds a single-lead lock for its session. It is not a sandbox: the launcher
flags you approve decide what a worker may do. Pair it with reviewed
[guardrails](guardrails.md) and keep manual recovery available.

Keep [runner.py](../scripts/runner.py) with matching `evolution.py` and
`decisions.py` (plus `audit.py` for audited runs) in project `scripts/`. Requires a
POSIX host with file locking, Python 3.10+ and a git repository with `_workspace/`
ignored. Run from the project root.

## Set up

1. Freeze the worklist with `plan` (and `preflight` for an
   [audited run](run-audit.md)). Do not start any item or clock by hand; the runner
   starts the session clock on its first wake.
2. Write one brief per planned item in `_workspace/tasks/<item>.md`: goal, paths,
   acceptance criteria and owner constraints. A missing brief stops the run.
3. Write `_workspace/runner.json`. Unknown keys are refused.

```json
{
  "mode": "observe",
  "launcher": ["copilot", "-p", "{prompt}", "--model", "auto", "--allow-all-tools",
               "--no-ask-user", "--deny-tool", "shell(git push)", "-s"],
  "budget_seconds": 7200,
  "stages": ["implementer", "qa"],
  "checks": {"*": ["python3", "scripts/verify.py"]},
  "protect": ["scripts/verify.py"],
  "stall_seconds": 600,
  "worker_timeout_seconds": 3600
}
```

| Key | Meaning |
|---|---|
| `mode` | `observe` (default) reports only; `dispatch` lets `wake` launch workers |
| `launcher` | argv template; `{prompt}`, `{item}`, `{role}` and `{report}` are substituted. Pin the model here (`--model auto` or a named model) so a change in the user's CLI settings cannot stop unattended workers. Claude Code example: `["claude", "-p", "{prompt}", "--permission-mode", "acceptEdits", "--disallowedTools", "Bash(git push:*)"]` |
| `budget_seconds` | active-time budget frozen by the first runner session |
| `stages` | worker roles per attempt; the first is the producer passed to `start --role` |
| `checks` | completion command per item or `*`; ignored when an audited plan pins them |
| `protect` | gate files that must not change; audited `gate_files` are always added |
| `route_args` | extra launcher args per route, e.g. a stronger model for `challenge` and `council` |
| `stall_seconds`, `poll_seconds`, `worker_timeout_seconds` | heartbeat window, poll interval and hard per-worker limit |

## Commands

```sh
python3 scripts/runner.py observe                      # what a wake would do; writes nothing
python3 scripts/runner.py wake                         # dispatch until complete or stopped
python3 scripts/runner.py wake --once                  # one item attempt, then stop
python3 scripts/runner.py hold --reason "owner review" # stop now; a running worker is ended
python3 scripts/runner.py rebaseline --decision "owner accepted the new gate"
```

`wake` is safe to call repeatedly from cron, launchd or CI: a second wake while one
is running returns `busy` with exit 0, and a worklist already closed at `HEAD`
returns `complete` without writing. Setting `HARNESS_RUNNER_HOLD=1` or the
`_workspace/runner/HOLD` file before a wake is a zero-write hold: the runner reads
and writes nothing. A hold set during a wake ends the worker at the next poll,
records `worker-end` and `session-stop` so the hold is not charged to the budget,
and exits without recording a failure. Delete the file to release it; the next wake
redispatches the same item, and refuses a dirty tree until the owner reconciles it.
`rebaseline` is the owner's action, so it still works under a hold and takes the
same lock: hold a running wake, then rebaseline.

## What one wake does

1. Takes the lock, then recovers a session left open by a crashed runner. It
   refuses if that session belongs to another lead or its worker is still alive.
   Recovery records `session-stop`; the crashed interval stays charged, so the
   budget never grows back.
2. Reconciles before dispatch: frozen plan, repository root, ignored `_workspace/`,
   clean tree, plan base is an ancestor of `HEAD`, writable ledger, audited plan
   pin, protected gate hashes against the first-wake baseline and the commits of
   every verified item. The tree, base, gate and verdict checks repeat before every
   later dispatch and the close, so a worker that undoes earlier work stops the
   same wake.
3. Stops for the owner (exit 3) on paused or escalated items, pending approvals,
   an exhausted budget or anything inconsistent. It never resumes them.
4. Starts a fresh session and dispatches the next item through each stage. Each
   worker is a new process with the brief, route guidance (`fix`, `challenge`,
   `council`), role brief from `evolution.py brief`, the check pinned at `start`,
   protected files and previous reports as data, not the prior conversation.
   Its environment names the run for opt-in hook traces: `HARNESS_RUN_ID` (the
   runner session), `HARNESS_ITEM`, `HARNESS_ROLE`, `HARNESS_DISPATCH` and
   `HARNESS_PARENT=runner` ([trace schema](trace-schema.md)).
5. Watches side effects only: `HEAD`, changed paths and `_workspace` artifacts.
   Output text and `_workspace/traces/` do not count. No change within `stall_seconds` (or reaching
   `worker_timeout_seconds`) ends the worker's whole process group, stashes any
   dirty tree and records `fail --gate heartbeat --class stalled-worker` (or
   `worker-timeout`); the retry is a fresh worker.
6. After a worker exits, records the first failing observation as one failure:
   a changed gate pauses the item; uncommitted work is stashed
   (`uncommitted-work`); no side effect is `no-progress`, or `worker-exit` with
   the exit code and the log's last line when the worker exited non-zero (often
   an unavailable model or expired login); a missing report is `missing-report`;
   a `fail` verdict uses the worker's class. Failures of the worker process
   itself (steps 5–6) are attributed to the dispatched role; a `fail` verdict is
   attributed to the item's producer, which caused the defect.
7. Runs the completion command itself, then `finish`. In an audited run a missing
   planned output is recorded as `missing-output`; if `finish` refuses, the item
   is paused rather than retried. Verified commits (every commit since the item's
   `start`, including owner commits in between) and their `git patch-id`s are
   journaled so a clean rebase keeps the verdict; rewritten patches stop the run
   for reverification.
8. At completion, reruns every item's pinned check on the final revision (both
   plain and audited runs) and records `session-stop`; audited runs also print the
   audit command. A failing close is journaled as `close-failed` and stops for the
   owner; later wakes at the same `HEAD` stop without writing or spending budget,
   and a new commit allows a retry.

Every runner action is appended to `_workspace/runner/journal.jsonl`; worker output
is in `_workspace/runner/logs/` and check output in `_workspace/runner/checks/`.
Failures also add a `recorded` row to the decision trail.

## Worker report

Each stage must commit its work, leave a clean tree and write the JSON report path
given in the prompt:

```json
{"item":"A","role":"qa","verdict":"pass","class":null,"summary":"...","checks":["python3 scripts/verify.py: exit 0"]}
```

The runner checks the report shape and verdict only. Its own run of the pinned
command, not the report, decides completion.

## Audited close

For a preflighted plan, the runner hashes each planned output at `finish`, then
at completion reruns every check on the final revision, rewrites the gate reports,
appends a superseding `passed` row per item and writes
`_workspace/audit/transcript.jsonl` from its journal. Each `source` is a
`runner:<journal id>`, so the originals are the journal and its logs. The runner
cannot attest what the owner did. For a plan with `gates`, the owner records each
`approve` and appends its `{"source": ..., "kind": "approval", "gate": ...,
"decision": ..., "revision": ...}` line for the final revision. A decision row the
owner adds (for example before a `resume`) needs a matching `{"source": <row
evidence>, "kind": "decision", "item": ..., "decision": ..., "result": ..., "row":
...}` line. A later close keeps approvals for its revision and decision lines for
still-active rows, and drops the rest, which the audit would refuse. Run the
printed `audit.py` command,
give an independent reviewer the packet plus `_workspace/runner/`, and save
`review.json` only after their approval, as in the [closing brief](run-audit.md).
Delivery is not certification.

## Exit codes and recovery

| Result | Exit | Next safe action |
|---|---|---|
| `complete`, `busy`, `hold`, `dispatched-once` | 0 | Audit, or wake again later |
| `needs-owner`, `paused`, `exhausted`, `gate-changed`, `inconsistent` | 3 | Read `reason`, reconcile with `status`, then resume or amend supervised |
| `cancelled` | 128 + signal | The in-progress item is paused; reconcile, then resume it explicitly. With nothing in progress, the next wake continues |

A protected gate change requires reverting it or an owner `rebaseline --decision`;
loosening a gate also needs independent proof. An audited `gate_files` change
also needs a new audited plan and `preflight` pin, because the audit compares the
pinned hashes, not the runner baseline. If no launcher is available on a
runtime, the run pauses and the supervised [evidence loop](evolution-loop.md)
still works unchanged.
