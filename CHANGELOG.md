# Changelog

This project follows [Semantic Versioning](https://semver.org/).

## [0.0.1] - 2026-11-30

### Added

- **Initial POC fork from `revfactory/harness` v2.1.0** into `claude-harness-kit`.
- **Full English translation across all skills, templates, and documentation:**
  - `skills/harness/SKILL.md` (7-phase team-architecture factory workflow)
  - `skills/evolve/SKILL.md` (5-phase delta-driven harness evolution workflow)
  - All 9 reference guides under `skills/harness/references/`
  - `README.md`, `CONTRIBUTING.md`, `docs/quickstart.md`, and `docs/migration-v1-to-v2.md`
- **Plugin & self-hosted marketplace manifests** (`.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`) configured for `claude-harness-kit@claude-harness-kit-marketplace`.
- **Upstream attribution** via `LICENSE` (Apache-2.0) and `NOTICE`.

### Changed

- Updated internal skill cross-references (`harness:evolve` -> `claude-harness-kit:evolve`) and removed non-English trigger/template defaults so every generated harness defaults cleanly to English (while still honoring explicit user language preferences).
