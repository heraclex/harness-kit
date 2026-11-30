# Contributing to claude-harness-kit

Contributions are welcome. Keep things concise—follow principles rather than bloated rules.

## Principles

1. **Skills are instructions for agents.** Do not put user manuals, marketing copy, or general knowledge Claude already knows inside `SKILL.md`.
2. **Context is a shared budget.** Keep `SKILL.md` under 500 lines and move details into `references/`. Every sentence should earn its token cost.
3. **Explain why.** Give the reasoning behind constraints rather than bare "ALWAYS/NEVER" rules so agents handle edge cases consistently.
4. **Target the current runtime only.** Do not introduce experimental flags, removed APIs (`TeamCreate`, `TeamDelete`), or unjustified blanket model pins.
5. **Keep everything English-canonical.** All skills, references, templates, and docs in this repository are maintained in clear English.

## PR Checklist

- [ ] Changes are consistent across `SKILL.md` and any affected `references/` files.
- [ ] Any `description` edit affecting skill routing was verified with should-trigger and near-miss test queries.
- [ ] `CHANGELOG.md` includes an entry for the change.
- [ ] Versions match across `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, and `README.md`.
- [ ] No unintended non-English strings or legacy v1 artifacts (`TeamCreate`, `TeamDelete`, `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS`) were introduced.
