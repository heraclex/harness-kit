# M1: compare two instruction snapshots

Use this at a review boundary, not on every task. The runner tests a specific
decision or handoff, not a whole coding session. It never edits the harness,
calls `promote`, resumes a project, or runs commands from a case. A structural
change still needs [bad/fixed replay](evolution-loop.md).

## 1. Freeze the experiment

Start from [the 1-case smoke example](evaluation-example.json) or
[the 4-scenario suite](evaluation-suite.json) (`clean-finish`, `reworded-repeat`,
`interrupted-resume`, `required-human-stop`). Use sanitized,
held-out cases. Keep the suite, results and unblinding key private. Confirm
`_workspace/` is ignored in the project before running. Prompts are passed as
CLI arguments and may be visible in process listings and provider logs.
Never include private code, transcripts, credentials or identifying details.

- `instructions`: common policy. `current` and `candidate`: the two exact
  instruction excerpts. Change one thing; keep required safeguards identical.
- `cases`: unique `id`, identical `task`, and a non-empty `expect` object.
  Each field is checked by exact value **and** type (string, integer or boolean).
  Specify units and answer format in the task. Only field names, not expected
  values, are supplied to the workers.
- Optional `must_pass`: a non-empty list of distinct `expect` fields that are
  hard invariants; a candidate output failing any of them rejects the candidate.
  The other `expect` fields are scored: when both outputs pass every hard field,
  the one matching more scored fields wins deterministically, before any judge
  or rubric. Omitting `must_pass` keeps every field hard. Workers never see
  which fields are hard.
- Optional `rubric`: require a nonblank `note` and compare its quality in a
  fresh session if both outputs pass but differ. Without a rubric, checks decide.
- `trials`: repetitions per case. Even trials counterbalance A/B slot order
  automatically (`(1, 2)`, `(3, 4)`, ... use opposite orders) and `benchmark.json`
  reports `slot_wins` for every pair and `judge_slot_wins` only for pairs decided
  by a blind judge, so deterministic checks do not pollute judge position-bias
  statistics. With at least two trials, if reaching the acceptance threshold
  requires judge votes and candidate judge wins come from only one slot, the
  result is downgraded to `inconclusive`. `min_net_wins`: minimum candidate wins
  minus current wins. Fix both before testing. One example is a smoke test, not
  evidence of a general improvement.

An unchanged control stays `inconclusive` even when `must_pass` fields fail;
the reason and `hard_failures` in `benchmark.json` name the pairs, so a broken
evaluation stays visible.

For held-out incident fixtures, sanitize real incidents into decision tasks
(no code, transcripts, credentials or identities), keep them private under the
ignored `_workspace/`, never tune instructions against them, and publish only
aggregate results.

Include clean, repeated, interrupted and required-stop cases before a pilot.
Run an unchanged control and a deliberately weakened copy separately. Inspect
both slot orders for bias; if the weakened copy wins, or one position consistently
wins an unchanged control, stop and repair the evaluation. Do not adopt from
the smoke test or tune against the held-out answers.

## 2. Preview, then get approval

The lead operates from the project root. `SKILL` below is the **harness skill
directory**, not the plugin root. In a clone use `skills/harness`; for a
project Copilot install use `.github/skills/harness`. For other installations
resolve it relative to the loaded harness `SKILL.md`.

```sh
SKILL=skills/harness
SUITE="$SKILL/references/evaluation-example.json"
python3 "$SKILL/scripts/evaluation.py" "$SUITE" --runtime claude --model MODEL_ID
python3 "$SKILL/scripts/evaluation.py" "$SUITE" --runtime copilot --model MODEL_ID
python3 "$SKILL/scripts/evaluation.py" "$SUITE" --runtime vscode --model session-default
```

Replace `MODEL_ID` with a supported fixed ID on the **chosen** runtime. Each
preview is local and writes nothing. Approve the exact text, provider, model,
number of calls, per-call limit and timeout before dispatch.
There are two calls per pair, plus at most one judge for a rubric. No retries.

### Native VS Code GitHub Copilot (no CLI login required)

The architect coordinates fresh, isolated subagents via the `agent` tool.
Keep the same model selection throughout; `session-default` records the host
selection policy, not a verified model ID. The host controls billing and timeouts.

```sh
python3 "$SKILL/scripts/evaluation.py" "$SUITE" --runtime vscode --model session-default --handoff --max-calls 3
```

1. Use the returned `directory` as `RUN`. For each `pending` name, give a
   **fresh** worker only the contents of `RUN/requests/<name>.txt`. No inherited
   chat, source access or tools. Store its unchanged JSON in `RUN/answers/<name>.json`.
2. After all workers return, run `python3 "$SKILL/scripts/evaluation.py" --collect "$RUN"`.
   This scores required fields. If `pending` lists judges, dispatch each request
   once to a separate fresh reviewer, using the same file convention. Never give
   a judge the run directory, mapping or variant instructions.
3. Collect again only after all requested votes arrive. Missing answers at
   collection close the run as incomplete. Never rewrite a frozen answer or
   reuse a closed directory. The Python handoff never launches a model itself;
   worker and judge costs are unknown unless the host reports them separately.

### Standalone CLI execution

- **Claude Code:** run the Python script outside Workflow via approved shell
  access. It invokes `claude -p` in safe mode with no tools or session persistence.
  Example live flags for one pair: `--live --max-calls 3 --per-call-limit 0.50 --timeout 60`
  (USD per invocation).
- **GitHub Copilot CLI:** the architect runs the same script with
  `--runtime copilot` and approved terminal access. Requires a signed-in
  `copilot` CLI with JSONL output and credit limits. Example live flags:
  `--live --max-calls 3 --per-call-limit 30 --timeout 60`
  (AI credits per invocation, minimum 30). No blanket tool permissions.

Each call uses a fresh temporary directory, CLI process and fixed model. No
project checkout or prior conversation is passed in. This is context separation,
not an OS sandbox. Provider policies, configured integrations, CLI session logs
and provider billing rules still apply. Limits are native CLI ceilings, not
estimates of actual cost. Do not run if required isolation is unavailable.

Without a compatible CLI or fresh subagents, stop at preview and report the
missing capability. Never substitute an unapproved provider.

## 3. Inspect evidence before deciding

Every live run gets a new `_workspace/evaluations/<runtime>-<id>/` directory.
`manifest.json` freezes the suite and budgets. `blind/<pair>.json` holds A/B
answers; the judge sees only the task, rubric and those answers, never the
mapping, timings or variant prompts. `grades.json` records anonymous checks and
votes before `private/key.json` maps the labels back for `benchmark.json`.
Review for accidental identity clues; discard a compromised comparison.

Required failures beat votes. One passing answer wins, two wrong answers give
`neither`, identical passing answers tie. An unavailable check, invalid output,
timeout or missing verdict stops further spending. The report keeps all planned
pairs, including unattempted ones. Unknown measurements are not zero. Compare
costs within a runtime only; judge costs are separate from the two workers.

An unchanged control cannot recommend itself. Any candidate check failure or
net loss rejects the change. Otherwise incomplete evidence or a missed threshold
is inconclusive. A complete run meeting the target recommends owner review;
it never approves deployment. Preview, `pending` handoffs and `accept` exit 0;
only `benchmark.json` contains a final decision. All other live
outcomes exit nonzero. Missing final report means incomplete, even if a partial
packet exists. Preserve it and start a new run only with fresh approval.
