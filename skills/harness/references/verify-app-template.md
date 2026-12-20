# Verify-App Skill Template

Fill this in to generate a project's `verify-<app>` skill. Place it at `.claude/skills/verify-<app>/SKILL.md` (Claude Code) or `.github/skills/verify-<app>/SKILL.md` (VS Code Copilot). The skill launches the real artifact, checks health, drives features, captures evidence and cleans up.

## Rules

- Ready only after one full end-to-end run with evidence recorded under `_workspace/`.
- Any skipped, unavailable or unverifiable step fails the run. A missing tool is a failure, never a pass.
- Never edit product code, fixtures or the gate itself. Write only under `_workspace/` and temp dirs it creates.
- Exit nonzero on any failure and propagate child exit codes, so it can be pinned as the completion command: `python3 scripts/evolution.py start ITEM -- <verify command>`.
- Run Cleanup on success, failure and interruption.

## Skill skeleton

```markdown
---
name: verify-<app>
description: Launch <app>, check health, exercise its features and capture evidence. Use when asked to verify, smoke-test, QA or sign off <app>, before declaring work complete, or after changes to <paths/modules>. Not for unit tests or code review.
---

# Verify <app>

Entry command: `<single command that runs Launch -> Doctor -> Drive -> Evidence -> Cleanup>`
```

## Launch

Start the real artifact, not a mock.

- Command: `<exact start command>`; working dir: `<dir>`
- Ports: `<port>` (fail if already in use; never stop unknown processes)
- Env: `<VAR=value>` for non-secret values; name secret vars only, read from the environment
- Readiness timeout: `<N>s`; on timeout, fail and print the last log lines after
  redacting secrets (tokens, keys, passwords, credentials in URLs)
- Record PID and log path in `_workspace/verify-<app>/run.json`

## Doctor

Fail loudly before driving anything.

- Required tools present: `<tool --version>` for each; missing = FAIL
- Process alive and port listening
- Health endpoint or probe: `<command>` returns `<expected>`
- Dependencies reachable (db, services, seed data): `<command>`
- Print one `PASS`/`FAIL` line per check; any `FAIL` aborts with nonzero exit

## Drive

Exercise every user-visible feature that matters. Each row is mandatory.

| Feature | Command or interaction | Expected observation | Evidence path |
|---|---|---|---|
| `<feature>` | `<exact command / click path / request>` | `<exact status, text or state>` | `_workspace/verify-<app>/<feature>.<ext>` |

- Assert on observed output, not on exit code alone.
- Include at least one negative case (bad input is rejected).
- Use Playwright, curl or the CLI directly, whichever the app exposes.
- A row that cannot run is FAIL, not skipped.

## Evidence

- Capture per row: command output, HTTP response, screenshot or video, relevant log excerpt.
- Naming: `_workspace/verify-<app>/<UTC timestamp>-<feature>.<ext>`; keep a `summary.md` with one row per Drive entry and its PASS/FAIL.
- Never capture secrets: redact tokens, cookies, auth headers and env dumps before writing.
- Reviewers must be able to confirm each expected observation from the saved files alone.

## Cleanup

- Stop only processes recorded in `run.json`; wait for exit, then force-stop if needed
- Remove temp dirs, containers, test data and ports it created; keep `_workspace/verify-<app>/` evidence
- Idempotent: safe to run twice or after a crash; missing state is not an error
- Cleanup failure fails the run

## Ready check

Before marking the skill ready, run the entry command once end to end on a clean checkout and confirm: all Doctor checks pass, every Drive row has evidence, Cleanup leaves no processes or ports, and a deliberately broken feature makes the run exit nonzero.
