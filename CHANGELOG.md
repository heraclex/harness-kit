# Changelog

This project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

- Add opt-in M1 blind comparison of harness instructions through Claude Code
  and GitHub Copilot CLI, with a no-spend preview, typed checks, independent
  grading, local evidence and a VS Code Copilot handoff.
- Use placeholder paths in the quickstart's local-clone install examples.

## [0.0.3] - 2026-12-17

- Add an opt-in Python helper for long-running teams: local checkpoints, class-based
  retry limits, scoped briefs, completion checks and bad/fixed regression replay.
- Connect generation, QA and evolution across Claude Code and VS Code Copilot.
  Existing teams can still evolve from reports without installing the helper.
- Document the [agent team process](README.md#how-the-agent-team-works) and
  [adoption plan](PLAN.md) for supervised and unattended runs.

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
