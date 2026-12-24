# Contributing to harness-kit

Contributions are welcome. Keep things concise—follow principles rather than bloated rules.

## Principles

1. **Skills are instructions for agents.** Do not put user manuals, marketing copy, or general knowledge Claude already knows inside `SKILL.md`.
2. **Context is a shared budget.** Keep `SKILL.md` under 500 lines and move details into `references/`. Every sentence should earn its token cost.
3. **Explain why.** Give the reasoning behind constraints rather than bare "ALWAYS/NEVER" rules so agents handle edge cases consistently.
4. **Target the current runtime only.** Do not introduce experimental flags, deprecated APIs, or unjustified blanket model pins.
5. **Write clearly.** Keep skills, references, templates, and docs concise and unambiguous.

## Development environment

Use [uv](https://docs.astral.sh/uv/) for Python in this clone; do not use `pip`,
`venv` or other environment managers. Run the tests with
`uv run python -B -m unittest discover -s tests`, and add development-only packages
with `uv add --dev <package>` so `uv.lock` records them. The bundled scripts under
`skills/` and `scripts/` stay standard-library only and run with any Python 3.10+,
so installing the harness never requires uv.

## GitHub workflow

1. **Open an epic before coding.** Use a GitHub issue labeled `epic` for one outcome
   (for example, M1). Define scope and acceptance criteria. If a release is planned,
   use a version milestone to group the epic and its issues, not as a substitute for the parent.
2. **Create a native sub-issue for each implementation task.** Keep the technical
   decisions, acceptance checks and verification evidence on that issue.
3. **Work on an epic branch.** Keep each commit focused on one child and reference
   its issue number in the message, e.g. `fix: preserve role-specific lessons (#24)`.
4. **Open one integration PR to `main` per epic.** Summarize the outcome, verification
   and compatibility changes. Put `Closes #<epic>` and a separate `Closes #<child>`
   for each delivered child in the PR body so GitHub closes them on merge.
   Link unfinished follow-ups without closing them.
5. **After merge**, verify issue closure and link each child to its commit on `main`
   if rebasing changed the SHA. Tagging and releasing are separate decisions.

## PR Checklist

- [ ] The PR links the epic and delivered children, and each implementation commit references its child issue.
- [ ] Changes are consistent across `SKILL.md` and any affected `references/` files.
- [ ] Any `description` edit affecting skill routing was verified with should-trigger and near-miss test queries.
- [ ] `CHANGELOG.md` includes an entry for the change.
- [ ] Versions match across `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `scripts/install-vscode.py`, `pyproject.toml` (then run `uv lock`) and `README.md`.
- [ ] No deprecated runtime references or unjustified blanket model pins were introduced.
