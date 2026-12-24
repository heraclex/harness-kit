# Agent-team traces (M7b)

[traces.py](../scripts/traces.py) gives the viewer one timeline of who did what:
which agent started, who delegated to whom, which gate passed or failed, and when
a person was needed. It reads the journals the harness already writes, and, if you
opt in, events from Claude Code and Copilot CLI hooks. Python 3.10+, standard
library only.

Tracing never steers a run. Writers never raise, `hook` prints nothing and always
exits 0, and nothing creates `_workspace/` when it is missing.

## Sources

| Source | File | Needs hooks |
|---|---|---|
| Program driver | `_workspace/program/journal.jsonl` | no |
| Wake-up runner | `_workspace/runner/journal.jsonl` and each archived `_workspace/program/<epic>/state/runner/journal.jsonl` | no |
| Ledger, for teams without the runner | `evolution.jsonl` in the same folders, read only when that folder has no runner journal | no |
| CLI hooks (opt-in) | `_workspace/traces/<run_id>/<agent>-<writer>.jsonl` | yes |
| `traces.py emit` | the same shard folder | no |

Without hooks the viewer still shows the team: workers, reviewers, gates and owner
stops come from the journals. Hooks add the lead's own prompts, sub-agents, tool
calls and permission waits.

## Record (schema v1)

One JSON object per line. Unknown fields are kept.

| Field | Meaning |
|---|---|
| `v` | schema version, `1` |
| `ts` | epoch milliseconds; ISO-8601 strings are accepted on read. May be missing. |
| `event` | one of the seven events below (required) |
| `from`, `to` | agent names: lowercase, one line, at most 40 characters on write |
| `item` | worklist item or epic |
| `kind` | event detail: message kind, gate outcome, stop reason, tool name |
| `summary` | one redacted line, at most 300 characters |
| `artifact` | a path relative to the project, or a URL |
| `duration_ms`, `tokens`, `round` | integers |
| `run_id` | runner session, `program`, or the CLI session id |
| `dispatch` | runner or program dispatch id |
| `source` | `claude`, `copilot`, `hook`, `emit`, `program`, `runner` or `ledger` |
| `agent_id`, `outcome` | CLI sub-agent id; tool result type |

| Event | Meaning |
|---|---|
| `agent.start` / `agent.stop` | an agent or worker began or ended; `to` is who started it |
| `message` | one agent to another: `prompt`, `delegate`, `reply`, `task`, `plan`, `merged`, ... |
| `tool.call` | a tool finished (`kind` is the tool) |
| `gate.result` | a check, review, acceptance or audit outcome |
| `artifact.written` | a file written, a pull request published, an epic archived |
| `human.needed` | the run waits for a person: a permission prompt, a merge gate, an owner stop |

On read every event also gets `t` (its effective time), `src` (its file) and `n`
(its line).

## Writing

- One shard per writer: `_workspace/traces/<run_id>/<agent>-<writer>.jsonl`. Names
  keep only `A-Za-z0-9._-`, at most 48 characters, so they cannot leave the folder.
- `writer` is the first 12 characters of the CLI session id, or the parent pid when
  there is none. (The plan said `<pid>`: a hook is a new process for each event, so
  a pid would make one shard per event.)
- Each line is one `O_APPEND` write under an exclusive `flock`, mode `0600`, and
  never follows a symlink. A line over 8 KiB has its summary cut to 120
  characters; if it is still too long it is dropped.
- Summaries are redacted before they are cut, with the same patterns as the viewer
  ([redaction.py](../scripts/redaction.py)). Redaction is best effort: keep secrets
  out of prompts and arguments.

Agents and scripts can add their own events:

```sh
python3 scripts/traces.py emit --event gate.result --from qa --to builder \
  --item M1-3 --kind failed --summary "2 of 14 tests fail" --round 2
```

`emit` exits 1 and writes nothing when the project has no `_workspace/`.

## Hook capture (opt-in)

```sh
python3 scripts/traces.py hooks           # print the hook config; writes nothing
python3 scripts/traces.py hooks --write   # merge it into .claude/settings.local.json
```

`--write` adds one `traces.py hook` command to each of `SessionStart`,
`UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `SubagentStart`, `SubagentStop`,
`Stop`, `Notification` and `SessionEnd`. It keeps every other setting and hook,
adds nothing that is already there, and refuses a file whose `hooks` is not an
object of lists. Keep `.claude/settings.local.json` out of version control. To turn
capture off, delete the entries whose command contains `traces.py`.

The command ends in `|| true`: Claude Code treats exit code 2 as "block this tool",
so a missing script must not fail. Hooks run in the agent's own permission
context; read the command before you merge it.

Both CLIs read this file and run the command through a shell, with
`CLAUDE_PROJECT_DIR` set (checked by real captures with Claude Code 2.1.332 and
Copilot CLI 1.0.129):

- **Copilot CLI** skips hooks in folders it does not trust. Add the project to its
  trusted folders, or run unattended workers with `COPILOT_ALLOW_ALL=true`.
  It does not fire `SubagentStart`; the viewer opens the sub-agent's span from the
  `delegate` message instead. It reports no tool calls made inside a sub-agent,
  and its `Stop` carries no reply text, so a Copilot trace shows the prompt,
  delegations, the lead's own tool calls and the stops. Its payloads carry an ISO
  `timestamp`.
- **Claude Code** payloads carry no timestamp; the hook records the time it ran.

| Hook | Recorded as |
|---|---|
| `SessionStart`, `SessionEnd` | `agent.start` / `agent.stop` of the lead |
| `UserPromptSubmit` | `message` `prompt` from the parent to the lead; background-task notifications are skipped |
| `PreToolUse` on `Agent` or `Task` | `message` `delegate` to the named sub-agent; other tools are skipped |
| `PostToolUse` | `SendMessage` → `message`; `TaskCreate` / `TaskUpdate` → `message` `task`; file writes → `artifact.written`; anything else → `tool.call`. `Agent` is skipped (the sub-agent hooks cover it). |
| `SubagentStart`, `SubagentStop` | `agent.start` / `agent.stop` of the sub-agent |
| `Stop` | `message` `reply` from the lead; skipped when empty |
| `Notification` | `human.needed` |

### Attribution

The runner and the program start each worker with:

| Variable | Value |
|---|---|
| `HARNESS_RUN_ID` | runner session id, or `program` |
| `HARNESS_ITEM` | worklist item or epic |
| `HARNESS_ROLE` | the worker's role; becomes the lead's name in its traces |
| `HARNESS_DISPATCH` | the dispatch id in the journal |
| `HARNESS_PARENT` | `runner` or `program` |

Without them, the lead is `lead`, its parent `owner`, and the run is the CLI
session. The runner does not count `_workspace/traces/` as progress, so a chatty
worker that changes nothing still stalls.

## Reading

```sh
python3 scripts/traces.py list            # merged, redacted timeline (read-only)
python3 scripts/traces.py list --json     # {events, faults, program}
```

- A corrupt line becomes a fault and is skipped; the viewer shows the first one in
  its attention banner. An unterminated last line is a write in progress and is
  ignored.
- Files over 16 MiB are read from the tail. Symlinked run folders and shards are
  skipped. At most 2000 shards are read.
- Each source keeps its own order: an event without a time, or with an earlier
  time, takes the previous event's time. Sources are merged by time, then file,
  then line.
- Rounds: in the program, 1 plus the epic's rejected reviews; in the runner and
  ledger, 1 plus the item's recorded failures.
- Every string is redacted again on read.
