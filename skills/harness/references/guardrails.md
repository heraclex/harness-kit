# Review a guardrail proposal

Optional, off by default. From the target project root, run the installed harness
skill's [guardrails.py](../scripts/guardrails.py) with Python 3.10+:

```sh
python3 /path/to/harness/scripts/guardrails.py preview both
```

Choose `claude`, `copilot` or `both`. Show the owner the entire **add-only JSON
Patch diff** per settings file, the script, exact command list and limitations.
Each path is a JSON pointer; `/-` appends an entry. A missing file starts as `{}`.
The preview neither prints existing values nor writes files. Invalid JSON, linked
paths or incompatible containers require manual review. An empty patch means the
entries exist, **not** that a runtime loaded them.

**Decline or no answer:** stop here. Never install settings, hook files or scripts
on the owner's behalf. Do not treat an unavailable guard as active.

## Owner-only adoption

1. Check project trust, runtime policy, Python on the execution host and any
   existing hooks. Review each change; preserve stricter rules. Back up the two
   affected files locally if present. Re-preview after any settings change.
2. Only after explicit approval, the owner places a reviewed copy at project
   `scripts/guardrails.py` without overwriting existing work. Protect it and
   settings from worker edits. Manually merge only the approved additions into
   `.claude/settings.json` or `.github/hooks/hooks.json`. Never replace the file
   with the patch. The sample commands target POSIX shells.
3. [Claude Code](https://code.claude.com/docs/en/hooks) uses `PreToolUse` and
   `hookSpecificOutput`. [VS Code's Copilot target](https://code.visualstudio.com/docs/agent-customization/hooks)
   uses GitHub's [version 1 `preToolUse`](https://docs.github.com/en/copilot/reference/hooks-reference)
   and a top-level decision. Copilot can also load Claude settings; check for
   duplicate handlers when targeting both. Verify the selected harness, not
   just the selected model.
4. In a new supervised session on each target, inspect loaded hooks and request
   `git status --short` (normal permissions) and `echo guard-check` (must be
   denied). If a hook is absent, times out, or behaves differently, stop relying
   on it. Keep manual approval and verification; do not start an unattended run.
5. Roll back by removing just those additions and the owner-added copy if unused.
   Recheck the original settings and restart the session.

## Boundaries

Only `git status`, `git status --short`, `git diff --stat` and
`git diff --cached --stat` pass the shell filter unchanged. `{}` defers to
ordinary permissions; the hook **never grants** access. Everything else, including
pushes to any branch, compound commands, tests and ledger writes via the shell,
is blocked. Have the owner run approved gates manually or separately review
additional exact strings in `COMMANDS` before adoption. Re-test both handlers.

Direct file requests check project containment, resolved links, `.env` variants,
`.pem`/`.key`, `secrets/`, `.ssh/`, `.git/`, `.claude/`, `.github/hooks/` and
the guard script. Bulk `apply_patch` is refused; use a single-file edit. This
is not a sandbox: unknown tools, indirect reads, search results, other credential
names, Git configuration, disabled hooks and runtime timeouts need independent
controls. Keep secrets outside the project and enforce protected branches at the
forge. No Stop hook, wake-up, environment changes or model calls are required.
