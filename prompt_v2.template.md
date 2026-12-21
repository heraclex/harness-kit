Build a harness for this project targeting <TARGET_RUNTIME: Claude Code | VS Code GitHub Copilot | both>.

CONTEXT
Read PLAN.md, CLAUDE.md, and/or .github/copilot-instructions.md (if present) first.
This harness is a DEVELOPMENT team that helps build <PROJECT_NAME> milestone by
milestone (not runtime agents inside the application).

PROCESS
- Phase 0–2 first: audit any existing `.claude/`, `.github/`, or `.agents/` setup,
  then present the proposed execution mode, team structure, agent frontmatter
  (`name`, `description`, `tools`, `model`, and `handoffs` for VS Code), skills,
  and evidence-loop wiring. Wait for my approval before writing files.
- Use the Milestone Delivery preset and include the worker contract at each kickoff.
  Keep the team small (4 agents max): planner, implementer, qa, reviewer.
  Choose the execution mode from control-flow shape (sub-agent pipeline by
  default; use Workflow or persistent agents only when justified).
- Put the orchestrator in `.claude/skills/milestone/SKILL.md` (Claude Code)
  and/or `.github/agents/<project>-orchestrator.agent.md` + shared `.agents/skills/`
  (VS Code / dual-target), with Step 0 resume/re-run handling and `## Test Scenarios`.
- Keep `CLAUDE.md` and/or `.github/copilot-instructions.md` minimal (pointer +
  Change History table only; never duplicate full agent/skill catalogs).

AGENT FRONTMATTER & TOOL BOUNDARIES
- `implementer`: read, search, write/edit, and shell (scoped to project checks).
- `reviewer`: read-only tools only (no file edits or scratch/probe files in the repo).
- `planner`: docs/plan updates only.
- `qa`: execution + test tools; may add missing tests under `tests/` only.
- For VS Code Copilot, mark internal helper agents `user-invocable: false` and use
  `send: false` on handoffs that stop for human approval.

EVIDENCE LOOP & EVOLUTION (v0.0.3+)
- Opt into `scripts/evolution.py` (copied from the harness skill into project
  `scripts/evolution.py` without overwriting local work; single-lead serial writer
  to `_workspace/evolution.jsonl`).
- Freeze the approved completion command per item with `start` and close only with
  `finish` against the exact original command + linked QA/review evidence.
- Log confirmed failures once per root cause by broken invariant slug (`--class`),
  never by error text. Give all findings from one attempt the same unique
  `--attempt` ID, even when their evidence is in separate reports. The item takes
  the most severe route from that attempt: `fix` -> `challenge` -> `council` ->
  `escalate` (or cap at 8).
- Pass scoped role briefs (`brief <role>`, max 5 reminders) before each dispatch.
- At milestone boundaries only, run `/harness-kit:evolve` (or `/evolve`):
  - Prefer structural enforcement (`promote` proven against separate known-bad
    and fixed fixtures) over adding prose, then retire the replaced reminder.
  - Keep stricter project retry limits and human stops above helper defaults.

BLIND A/B EVALUATION (M1, v0.0.4+)
- Before adopting non-trivial prompt or handoff changes, stage **one** change
  and preview an M1 comparison with `scripts/evaluation.py` (zero model calls).
- Run live comparisons only after I approve the exact text, runtime
  (`claude`, `vscode`, or `copilot`), fixed model ID, `--max-calls`, and per-call
  limit. Never include private code, transcripts, or secrets in evaluation suites.
- Require counterbalanced even trials (`trials >= 2`) and control checks
  (weakened copy loses; unchanged control shows no systematic slot bias;
  incomplete trials never pass). Even an `accept` verdict requires my approval
  before editing live harness files.

RULES THAT MUST SURVIVE
- Preserve existing rules in `CLAUDE.md` / `.github/copilot-instructions.md`.
- Human stops: pause after planner task breakdown when required, and STOP after
  each milestone (planner -> implementer -> QA -> planner sync -> reviewer -> STOP).
  Never start the next milestone or reset an escalated budget without confirmation.
- Stricter project retry caps: <e.g., max 2 fix loops for QA FAIL and max 2 for
  Reviewer FAIL, then stop and ask me>.
- Git workflow: one branch per milestone, never touch `main`, never force-push,
  never push or open a PR without my explicit instruction.
- Tooling & verification: <e.g., `uv run pytest`, `uv run ruff check .` wrapped
  in a committed `scripts/verify.py` that exits nonzero on any failed/skipped check>.
- Safety & secrets: <e.g., never read/commit `.env` or secrets, never disable TLS,
  no real external API/LLM calls in tests or QA — use mocks/fake providers>.
- Propose deny guardrails (`.claude/settings.json` and/or `.github/hooks/hooks.json`)
  as a diff for my review. Never install hooks or edit settings; I apply approved changes.

AGENT RESPONSIBILITIES & ADVERSARIAL CHECKLIST
- Planner: reads PLAN.md, breaks milestone into commit-sized tasks, maintains
  `docs/milestones/<M>.md`, and reconciles PLAN.md at milestone close.
- Implementer: implements approved tasks + tests, runs cheapest relevant checks
  first, commits per logical unit.
- QA: runs verification commands in isolated temp config, writes missing tests,
  reports PASS/WARN/FAIL with exact command, input, and observed output.
- Reviewer: fresh, read-only adversarial review requiring reproducible evidence
  for every blocking finding, checking:
  <list 4–7 project-specific failure modes, e.g., schema/migrations, idempotency,
   auth/CSRF/XSS, input validation, untrusted data boundaries, secrets/TLS,
   config/doc parity>.

MODELS
- Claude Code: select per-agent `model:` by task complexity using models available
  on my provider (e.g., fast/cheap tier for QA, standard tier for implementer and
  routine planning, top reasoning tier for reviewer or hard design milestones
  only — ask before escalating tiers; never blanket-pin one tier).
- VS Code GitHub Copilot: omit `model:` in `.agent.md` by default so VS Code uses
  the active session model, unless I specify explicit Copilot model slugs.

OUT OF SCOPE NOW
<e.g., Do not add unattended wake-up loops, external review providers, or
deployment agents yet; keep boundaries explicit so we can extend later.>
