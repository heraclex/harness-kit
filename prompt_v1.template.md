Build a harness for this project targeting Claude Code.

CONTEXT
Read PLAN.md and CLAUDE.md (if present) first. This harness is a DEVELOPMENT
team that helps build <PROJECT_NAME> milestone by milestone (not runtime agents
inside the app).

PROCESS
- Phase 0–2 first: audit any existing `.claude/` setup, then show me the
  proposed execution mode, team structure, agent frontmatter (`name`,
  `description`, `tools`, `model`), and skills, and wait for my approval
  before generating any files.
- Keep the team small (4 agents max): planner, implementer, qa, reviewer,
  arranged as a sequential Producer-Reviewer pipeline per milestone using
  sub-agent delegation (not persistent collaborating agents or large fan-outs).
- Put the orchestrator in `.claude/skills/milestone/SKILL.md` (with Step 0
  resume/re-run handling and `## Test Scenarios`), and keep `CLAUDE.md` concise.

AGENT FRONTMATTER & TOOL BOUNDARIES
- Include `name`, `description`, `model`, and `tools` in every `.claude/agents/*.md`
  frontmatter.
- `implementer`: include both `Write` and `Edit`.
- `reviewer`: read-only tools only (omit `Write` and `Edit` — never create
  scratch or probe test files in the repo).
- `planner`: docs/plan updates only.
- `qa`: execution + test tools; only writes missing tests under `tests/`.

RULES THAT MUST SURVIVE
- Keep every existing rule in `CLAUDE.md` unchanged; only add the harness
  pointer, change history, and new rules below.
- Human gate: pause after the planner's task list when required, and STOP after
  each milestone (planner -> implementer -> QA -> planner sync -> reviewer ->
  STOP). Never start the next milestone without my confirmation.
- Max 2 fix loops for QA FAIL and max 2 fix loops for Reviewer FAIL, then stop
  and ask me.
- Propose the optional evidence loop for resumable work: agree on a completion
  command, record failures by class with repro evidence, and replay proposed
  checks at milestone close. Keep the human stops and stricter limits above.
- Git workflow: one branch per milestone, commits on milestone branch only,
  never touch `main`, never force-push, never push without my explicit "open PR".
- Tooling & environment: <e.g., uv for everything; never pip/pyenv/conda;
  verification commands: `uv run pytest`, `uv run ruff check .`>.
- Safety & secrets: <e.g., never read/commit `.env` or secrets, never disable TLS,
  no real external API/LLM calls in tests or QA — use mocks/fake providers>.
- Also configure `.claude/settings.json` deny guardrails for secrets and
  destructive git/shell commands.

AGENT RESPONSIBILITIES & ADVERSARIAL CHECKLIST
- Planner: reads PLAN.md, breaks milestone into commit-sized tasks, maintains
  `docs/milestones/<M>.md` and updates PLAN.md to match reality at the end.
- Implementer: implements approved tasks + tests, commits per logical unit.
- QA: runs test/lint/smoke commands in isolated temp config, writes missing
  tests, reports PASS/WARN/FAIL with exact command/output evidence.
- Reviewer: adversarial review against PLAN.md checking:
  <list 4–7 project-specific failure modes, e.g., schema/migrations,
   idempotency, auth/CSRF/XSS, input validation, untrusted data boundaries,
   secrets/TLS, CLI thinness, config/doc parity>.

MODELS
Only use models available on my gateway:
- `fable` (anthropic.claude-fable-5-2) -> planner, reviewer. Ask me before using it.
- `sonnet` (anthropic.claude-sonnet-5-5) -> planner, implementer
- `haiku` (anthropic.claude-haiku-5-5) -> qa
- `opus` (anthropic.claude-opus-5-5) -> reviewer (and ask me before using opus
  for planner on hard design milestones)
Do NOT always use `fable` or any other model tier, only on hard design milestones
(apply only for planner, reviewer), and do not blanket-pin `opus`.

OUT OF SCOPE NOW
<e.g., Do not create UI/deployment agents yet; add a rule keeping CLI/routes
thin so we can extend the harness when we reach that milestone.>