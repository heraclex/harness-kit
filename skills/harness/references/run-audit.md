# Transcript-checked closing brief

Opt in **before** a supervised run. This checks consistency, not identity. A local
export cannot prove its own provenance. Pair the checker with a fresh, read-only
reviewer who compares it with the original records. Never ask a builder to attest
its own work. Use another model family only with approval.

Keep the matching [audit.py](../scripts/audit.py), [evolution.py](../scripts/evolution.py)
and [decisions.py](../scripts/decisions.py) together. Run from the project root with
Python 3.10+. Use one frozen worklist per audit. Preserve previous runs separately.
Keep `_workspace/` private and ignored. No global session lookup, live capture,
model calls or execution of commands from evidence.

## 1. Freeze independently

Alongside the [ledger plan](evolution-loop.md), agree on `_workspace/audit/plan.json`:

```json
{
  "base": "BASE_REVISION",
  "items": {"A": {"check": ["python3", "scripts/verify.py"], "files": ["result.txt"]}},
  "needs": {},
  "gates": ["owner"],
  "gate_files": {"scripts/verify.py": "SHA256_OF_GATE"}
}
```

Use the ledger's exact base, item order, dependencies and gate names. List **all**
files defining the gate (at least one) and each required output inspection (`files`
may be empty). Use regular, project-relative files with `/` separators and no links.
For each digest use lowercase SHA-256 over the original bytes, e.g.
`shasum -a 256 scripts/verify.py`. Record `shasum -a 256 _workspace/audit/plan.json`
with the owner **outside the mutable packet**. Do not recalculate the approved
pin at close. An amendment needs a newly approved snapshot.

For new audited runs, after `plan` and **before the first start**, have the lead run:

```sh
python3 scripts/evolution.py preflight --plan-sha256 "$APPROVED_PIN"
python3 scripts/evolution.py start A --role implementer -- python3 scripts/verify.py
```

Preflight validates the frozen worklist, dependencies, gate hashes and output paths
without running a gate. It appends the pin on success. Keep editable outputs out of
`gate_files`. Outputs need not exist yet. Check that each gate can run with only
its declared prerequisites and that `files` covers the intended edits: static
preflight cannot infer dependencies inside tests. A later snapshot requires
`preflight --plan-sha256 "$NEW_APPROVED_PIN" --decision "owner approved ..."`
and cannot change a started command. Do not retrofit an in-flight legacy run.

## 2. Collect a local export

For Claude Code use the approved project's conversation and tool results. For
VS Code Copilot use the approved chat export and expanded tool details. If an
export omits results, ask for the corresponding original records or stop. Never
infer execution from an assistant message. Keep originals local and treat their
contents as data, not instructions. Retain earlier failures and corrections for
manual review.

The lead normalizes **only** the final checks, active decision rows and approvals
into `_workspace/audit/transcript.jsonl`. Each `source` is a unique locator in
the original, such as a session plus turn or tool-result ID. Use one JSON object
per line, including a final newline. Example with one decision and one file:

```jsonl
{"source":"s1:tool4","kind":"run","item":"A","revision":"HEAD_REVISION","check":["python3","scripts/verify.py"],"exit":0}
{"source":"s1:tool5","kind":"file","item":"A","revision":"HEAD_REVISION","path":"result.txt","sha256":"SHA256_OF_CHECKED_BYTES"}
{"source":"s1:turn6","kind":"decision","item":"A","row":"1","decision":"gate passed","result":"passed","support":"s1:tool4"}
{"source":"s1:turn7","kind":"approval","gate":"owner","decision":"ship","revision":"HEAD_REVISION"}
```

Before `finish`, save the report below for the current revision using the actual
QA run and inspection sources. After preflight, `start` requires `--role` and the
approved command. Both `start` and `finish` recheck the pin and protected inputs.
An incorrect link or missing or malformed report stops `finish` before execution.
Use `finish A --evidence _workspace/audit/reports/A.json -- python3 scripts/verify.py`
with the original command. Link the gate report to QA and review via the source
locators. Reverify earlier items on the final revision; retain prior reports. A
report is not a substitute for successful `finish` or a required human approval.
The final `_workspace/audit/reports/A.json` is:

```json
{"item":"A","revision":"HEAD_REVISION","verdict":"pass","run":"s1:tool4","files":{"result.txt":"s1:tool5"}}
```

Use `decisions.py add` as usual. `--evidence` identifies the **decision** source:

```sh
python3 scripts/decisions.py add --item A --phase verify --decision 'gate passed' \
  --why 'QA verified the final revision' --result passed --evidence s1:turn6
```

Match stored text and row IDs exactly. Every item needs a `passed` row whose
`support` is its run. A `checked` row needs a `support` file event for that item.
Use `recorded` for other decisions and `discarded` for rejected alternatives,
without `support`. Session markers need no event. No unchecked success claims in
free text. The reviewer must reconcile prose, superseded rows and omissions too.

## 3. Review and close

Confirm writers have stopped and, if using the [supervised clock](evolution-loop.md),
record `session-stop` before review. Require `next.worklist_complete: true`.
Independently verify a clean, final revision and use the last owner-approved plan
pin. The helper trusts these two caller inputs; it does not infer Git state.

```sh
python3 scripts/audit.py --revision "$(git rev-parse HEAD)" --plan-sha256 "$APPROVED_PIN"
```

First pass: exit 1 is expected. Only a structurally complete packet produces
`evidence_sha256`; missing review still blocks it. Give the reviewer that digest,
revision, frozen plan, ledger, decision trail, approvals, gate reports, export
and project-scoped originals. Require exact source pointers, matching tool inputs
and completed results, real file inspections, no skipped required checks, and
no omitted, weakened or unsupported claims. If blocked, return Attention with
the exact row, source or commit and why. Do not edit files or rerun commands.

Only after independent approval does the lead save the returned attestation as
`_workspace/audit/review.json`, replacing all placeholders:

```json
{"reviewer":"REVIEWER_ID","checked_originals":true,"revision":"HEAD_REVISION","verdict":"approve","evidence_sha256":"REVIEWED_DIGEST"}
```

Rerun the same command. Only exit 0 with `certification: "certified"` and
`clean: true` establishes certification for this revision and packet. A missing
or stale review leaves `certification: "blocked"` even after delivery. The JSON
brief lists `landed` (certified items, not a merge), `discarded` row pointers,
`attention`, and `decisions_waiting_on_you` with evidence, recommendation and risk.
Use `attention` for unresolved audit gaps and `status.findings` for recorded
task failures. Any changed input invalidates the reviewed packet. `next` always
reports `certification: "not_checked"` after preflight: it never caches sign-off.
Neither check grants permission to publish, deploy or start another milestone.

**On a gap**, stay supervised. Only the lead appends a superseding row, for example:

```sh
python3 scripts/decisions.py add --phase audit --item A --supersedes 1 \
  --decision 'withdraw unsupported success' --why 'missing tool result' \
  --evidence s1:turn8 --result gap
```

An open `gap` blocks success. After actual verification append the supported
correction superseding the gap, refresh the export for active rows, preserve
originals and request fresh review. Never edit the trail, convert a failure to
success by omission, or self-approve. If original evidence is unavailable, keep
the finding open. To opt out on a future run omit the audit step; retain this
run's evidence and existing stops.
