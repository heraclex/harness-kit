import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/harness/scripts"
EVOLUTION = SCRIPTS / "evolution.py"
MINING = SCRIPTS / "mining.py"
CHECK = (sys.executable, "check.py")
COMMIT = "4f2a9c1e7b3d5a6f8e9d0c1b2a3f4e5d6c7b8a9f"


class MiningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "check.py").write_text(
            "from pathlib import Path\n"
            "if Path('result').read_text() != 'ok': raise SystemExit('missing contract')\n")
        (self.root / "result").write_text("ok")

    def run_script(self, script, *args, code=0):
        result = subprocess.run([sys.executable, "-B", script, *args], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def evolve(self, *args):
        return self.run_script(EVOLUTION, *args)

    def mine(self, *args, code=0):
        result = self.run_script(MINING, *args, code=code)
        return json.loads(result.stdout) if code == 0 and args[0] != "table" else result

    def failed(self, item, evidence, category="contract", role="builder"):
        self.evolve("start", item, "--role", role, "--", *CHECK)
        self.evolve("fail", item, "--gate", "review", "--class", category, "--evidence", evidence)
        self.evolve("finish", item, "--evidence", "QA: report.txt", "--", *CHECK)

    def test_two_occurrences_make_one_candidate_and_replay_adds_none(self):
        self.failed("A", f"wrapper shape, fixed in {COMMIT} with token=sk-live-123456")
        # A retry of the same defect on the same item is a duplicate report, not an incident.
        self.evolve("start", "B", "--role", "builder", "--", *CHECK)
        self.evolve("fail", "B", "--gate", "review", "--class", "contract", "--evidence", "one")
        self.evolve("fail", "B", "--gate", "qa", "--class", "contract", "--evidence", "two")
        self.evolve("finish", "B", "--evidence", "QA: report.txt", "--", *CHECK)
        self.failed("C", "flaky wait", category="timing")

        first = self.mine("history")
        self.assertEqual((first["added"], first["one_offs"], first["incidents"]),
                         (["contract/builder"], 1, 3))
        stored = (self.root / "_workspace/mining/candidates.json").read_text()
        candidate = json.loads(stored)["candidates"]["contract/builder"]
        self.assertEqual(sorted(i["item"] for i in candidate["incidents"]), ["A", "B"])
        self.assertEqual(candidate["reason"], "2 distinct occurrences")
        self.assertEqual(candidate["ladder"][0], "architecture")
        self.assertNotIn(COMMIT, stored)
        self.assertNotIn(COMMIT[:7], stored)
        self.assertNotIn("sk-live-123456", stored)
        self.assertNotIn("timing", stored)

        replay = self.mine("history")
        self.assertEqual((replay["added"], replay["updated"], replay["candidates"]), ([], [], 1))
        self.assertEqual((self.root / "_workspace/mining/candidates.json").read_text(), stored)

        self.failed("D", "third shape")
        later = self.mine("history")
        self.assertEqual((later["added"], later["updated"]), ([], ["contract/builder"]))

    def test_one_offs_wait_for_an_occurrence_in_a_later_run(self):
        first, second = self.root / "m1.jsonl", self.root / "m2.jsonl"
        first.write_text(json.dumps({"class": "naming", "item": "PR 12", "evidence": "a"}) + "\n")
        second.write_text(json.dumps({"class": "naming", "item": "PR 15", "evidence": "b"}) + "\n")
        report = self.mine("history", "--observations", str(first))
        self.assertEqual((report["added"], report["one_offs"], report["pending"]), ([], 1, 1))
        pending = self.root / "_workspace/mining/pending.json"
        held = pending.read_bytes()
        self.assertEqual(self.mine("history", "--observations", str(first))["added"], [])
        self.assertEqual(pending.read_bytes(), held)
        report = self.mine("history", "--observations", str(second))
        self.assertEqual((report["added"], report["pending"]), (["naming/unattributed"], 0))
        stored = json.loads((self.root / "_workspace/mining/candidates.json").read_text())
        self.assertEqual(sorted(i["item"] for i in
                                stored["candidates"]["naming/unattributed"]["incidents"]),
                         ["PR 12", "PR 15"])

    def test_escapes_after_lesson_and_promotion_skip_the_prose_rung(self):
        self.failed("A", "shape")
        self.evolve("lesson", "contract", "--role", "builder", "--rule", "Check both ends.")
        self.failed("B", "shape again")
        self.failed("C", "slow", category="timing", role="qa")
        self.evolve("lesson", "timing", "--role", "qa", "--rule", "Wait on events, not sleeps.")
        self.failed("D", "slow again", category="timing", role="qa")
        self.mine("history")
        stored = json.loads((self.root / "_workspace/mining/candidates.json").read_text())
        self.assertEqual(stored["candidates"]["timing/qa"]["reason"], "escape after lesson")
        self.assertNotIn("scoped-brief", stored["candidates"]["timing/qa"]["ladder"])

        table = self.mine("table").stdout
        self.assertIn("| `timing` | qa | Wait on events, not sleeps. | **missing: recurring", table)

        bad = self.root / "bad"
        bad.mkdir()
        (bad / "check.py").write_bytes((self.root / "check.py").read_bytes())
        (bad / "result").write_text("bad")
        self.evolve("promote", "contract", "--bad", "bad", "--enforcer", "check.py",
                    "--expect", "missing contract", "--", *CHECK)
        self.failed("E", "shape escaped the check")
        result = self.mine("history")
        self.assertEqual(result["updated"], ["contract/builder"])
        stored = json.loads((self.root / "_workspace/mining/candidates.json").read_text())
        self.assertEqual(stored["candidates"]["contract/builder"]["reason"], "escape after promotion")
        self.assertEqual(stored["candidates"]["contract/builder"]["ladder"][0], "repair-enforcer")

        table = self.mine("table").stdout
        self.assertIn(f"| `contract` | any | (enforced) | `{sys.executable} check.py` |", table)
        guide = self.root / "CLAUDE.md"
        guide.write_text("# Rules\n")
        self.mine("table", "--check", "CLAUDE.md", code=1)
        guide.write_text("# Rules\n" + table)
        self.mine("table", "--check", "CLAUDE.md")

    def test_reverts_and_observations_dedupe_and_scorecards_compare(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

        git("init", "-q", "-b", "main")
        git("config", "user.email", "m@example.invalid")
        git("config", "user.name", "Miner")
        (self.root / "_workspace").mkdir()
        (self.root / ".gitignore").write_text("_workspace/\n")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        for name in ("x", "y"):
            (self.root / name).write_text(name)
            git("add", "-A")
            git("commit", "-q", "-m", f"add {name}")
            git("revert", "--no-edit", "HEAD")
            message = subprocess.run(["git", "log", "-1", "--format=%B"], cwd=self.root,
                                     capture_output=True, text=True).stdout
            git("commit", "-q", "--amend", "-m", message + "\nRole: builder\n")
        notes = self.root / "_workspace/review.jsonl"
        notes.write_text(json.dumps({"class": "naming", "item": "PR 12", "evidence": "rename",
                                     "source": "review"}) + "\n"
                         + json.dumps({"class": "naming", "item": "PR 15",
                                       "evidence": "rename again"}) + "\n")
        self.failed("A", "shape")
        baseline = self.mine("history", "--observations", str(notes))
        self.assertEqual(sorted(baseline["added"]), ["naming/unattributed", "revert/builder"])
        stored = (self.root / "_workspace/mining/candidates.json").read_text()
        heads = subprocess.run(["git", "rev-list", "--all"], cwd=self.root, capture_output=True,
                               text=True).stdout.split()
        self.assertTrue(heads and not any(sha in stored or sha[:7] in stored for sha in heads))
        self.assertEqual(self.mine("history", "--observations", str(notes))["added"], [])
        (self.root / "_workspace/baseline.json").write_text(json.dumps(baseline))

        self.evolve("start", "B", "--role", "builder", "--", *CHECK)
        self.evolve("finish", "B", "--evidence", "QA: report.txt", "--", *CHECK)
        compared = self.mine("history", "--baseline", "_workspace/baseline.json")
        rates = compared["comparison"]["builder"]
        self.assertEqual(rates["first_pass_rate"], {"now": 0.5, "baseline": 0.0, "change": 0.5})
        self.assertEqual(rates["failures_per_item"]["change"], -0.5)

    def test_transcript_mining_is_opt_in_scoped_and_idempotent(self):
        (self.root / ".claude/skills/release-notes").mkdir(parents=True)
        (self.root / ".claude/skills/release-notes/SKILL.md").write_text("---\nname: x\n---\n")
        lines = [
            {"type": "user", "cwd": str(self.root), "message": {"content": "Add the export command"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash",
                 "input": {"command": "git commit --no-verify -m wip"}},
                {"type": "tool_use", "name": "Task", "input": {"subagent_type": "builder"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "no"}]}},
            {"type": "user", "message": {"content":
                "No, run `make verify` before committing; use the release-notes skill. "
                "token=ghp_abcdefghijklmnopqrstuvwxyz123456"}},
            "not json",
        ]
        session = self.root / "session.jsonl"
        session.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n")
        self.mine("transcripts", "session.jsonl", code=2)

        first = self.mine("transcripts", "--opt-in", "session.jsonl")
        self.assertEqual(first["signals"], {"correction": 1, "discovered-command": 1,
                                            "missed-trigger": 1, "skipped-check": 1})
        self.assertEqual(first["used"], {"agents": ["builder"], "skills": []})
        stored = (self.root / "_workspace/mining/signals.json").read_text()
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz123456", stored)
        self.assertEqual(self.mine("transcripts", "--opt-in", "session.jsonl")["added"], [])

        other = self.root / "other.jsonl"
        other.write_text(json.dumps({"type": "user", "cwd": "/elsewhere/project",
                                     "message": {"content": "No, stop that"}}) + "\n")
        copilot = self.root / "copilot.jsonl"
        copilot.write_text("\n".join(json.dumps(line) for line in [
            {"type": "session.start", "data": {"context": {"cwd": "/elsewhere/project"}}},
            {"type": "user.message", "data": {"content": "Fix it"}},
            {"type": "user.message", "data": {"content": "No, stop that"}}]) + "\n")
        unscoped = self.root / "unscoped.jsonl"
        unscoped.write_text(json.dumps({"speaker": "operator", "text": "No, stop that"}) + "\n")
        result = self.mine("transcripts", "--opt-in", "other.jsonl", "copilot.jsonl",
                           "unscoped.jsonl")
        self.assertEqual([(s["file"], s["reason"].split(",")[0]) for s in result["skipped"]],
                         [("other.jsonl", "transcript belongs to another project"),
                          ("copilot.jsonl", "transcript belongs to another project"),
                          ("unscoped.jsonl", "no working directory recorded")])
        self.assertEqual(result["mined"], 0)

        signals = json.loads(stored)["signals"]
        ids = {entry["kind"]: entry["id"] for entry in signals.values()}
        proposals = [
            {"id": "verify-first", "signals": [ids["discovered-command"]], "route": "builder",
             "trigger": "before committing", "action": "run make verify", "checkable": True},
            {"id": "notes", "signals": [ids["missed-trigger"]], "route": "builder",
             "trigger": "when release notes are requested", "action": "load release-notes",
             "checkable": False},
            {"id": "same", "signals": [ids["missed-trigger"]], "route": "builder",
             "trigger": "When release notes are requested", "action": "load  release-notes",
             "checkable": False},
            {"id": "pinned", "signals": [ids["correction"]], "route": "builder",
             "trigger": "after 2026-01-04", "action": f"revert {COMMIT[:9]} at cli.py:12",
             "checkable": False},
            {"id": "elsewhere", "signals": [ids["correction"]], "route": "designer",
             "trigger": "always", "action": "ask first", "checkable": False},
            {"id": "vague", "signals": ["s-missing"], "route": "builder", "checkable": False},
        ]
        (self.root / "proposals.json").write_text(json.dumps(proposals))
        triaged = self.mine("triage", "proposals.json")
        self.assertEqual([p["id"] for p in triaged["accepted"]], ["notes"])
        self.assertEqual(triaged["accepted"][0]["status"], "pending-owner")
        self.assertEqual([p["id"] for p in triaged["enforcer_backlog"]], ["verify-first"])
        reasons = {r["id"]: " ".join(r["reasons"]) for r in triaged["rejected"]}
        self.assertEqual(set(reasons), {"same", "pinned", "elsewhere", "vague"})
        self.assertIn("duplicate of notes", reasons["same"])
        for what in ("a commit hash", "a date", "a line number"):
            self.assertIn(what, reasons["pinned"])
        self.assertIn("'designer', which this run did not use", reasons["elsewhere"])
        self.assertIn("unknown signal", reasons["vague"])
        self.assertIn("trigger and an action", reasons["vague"])
        self.assertEqual(self.mine("history")["backlog"], 1)


if __name__ == "__main__":
    unittest.main()
