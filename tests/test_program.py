import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/harness/scripts"
PROGRAM = SCRIPTS / "program.py"
PY = sys.executable
FAKE_LAUNCHER = """\
import json, os, subprocess, sys, time
from pathlib import Path
item, role, report, prompt = sys.argv[1:5]
control = Path(os.environ["FAKE_CONTROL"])
with (control / "calls.log").open("a") as stream:
    stream.write(f"{item} {role}\\n")

def write(data):
    Path(report).parent.mkdir(parents=True, exist_ok=True)
    Path(report).write_text(json.dumps(data))

if role == "planner":
    if (control / "slow-planner").exists():
        time.sleep(30)
    with (control / "seen.log").open("a") as stream:
        stream.write(f"{item} a.txt={Path('a.txt').exists()}\\n")
    write(json.loads((control / "plans.json").read_text())[item])
elif role == "reviewer":
    if (control / f"silent-{item}").exists():
        raise SystemExit(0)
    reject = (control / f"reject-{item}").exists()
    times = control / f"reject-times-{item}"
    if times.exists():
        left = int(times.read_text())
        times.write_text(str(left - 1))
        reject = left > 0
    write({"verdict": "reject" if reject else "approve", "checked_originals": True,
           "summary": f"{item} reviewed", "findings": ["weak test"] if reject else []})
elif role == "fixer":
    with (control / "fixer-prompts.log").open("a") as stream:
        stream.write(prompt + "\\n")
    if (control / "fixer-edits-gate").exists():
        Path("check.py").write_text(Path("check.py").read_text() + "# looser\\n")
    if (control / "fixer-leaves-branch").exists():
        subprocess.run(["git", "checkout", "-q", "-b", f"side-{time.time_ns()}"], check=True)
    with Path("fixes.txt").open("a") as stream:
        stream.write("fixed\\n")
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-q", "-m", f"{item}: address review"], check=True)
    write({"summary": "strengthened the weak test", "addressed": ["weak test"]})
else:
    if (control / "slow-implementer").exists():
        time.sleep(30)
    brief = Path(f"_workspace/tasks/{item}.md").read_text()
    outputs = next(line for line in brief.splitlines() if line.startswith("Planned outputs:"))
    for name in outputs.split(":", 1)[1].split(","):
        Path(name.strip()).write_text("ready\\n")
    if item.startswith("E02") and (control / "break-a").exists():
        Path("a.txt").write_text("broken\\n")
    if (control / "track-state").exists():
        write({"item": item, "role": role, "verdict": "pass"})
        subprocess.run(["git", "add", "-f", report], check=True)
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-q", "-m", f"{item}: deliver"], check=True)
    write({"item": item, "role": role, "verdict": "pass"})
"""
PUBLISH = """\
import os, sys
from pathlib import Path
branch, title, body = sys.argv[1:4]
assert Path(body).read_text().startswith("## "), body
control = Path(os.environ["FAKE_CONTROL"])
with (control / "publish-attempts.log").open("a") as stream:
    stream.write(branch + "\\n")
if (control / "publish-fail").exists():
    sys.exit("forge refused")
with (control / "published.log").open("a") as stream:
    stream.write(f"{branch} {title}\\n")
print("creating pull request")
print(f"https://forge.invalid/pull/{branch}")
"""
MERGE = """\
import os, subprocess, sys, tempfile
from pathlib import Path
branch = sys.argv[1]
control = Path(os.environ["FAKE_CONTROL"])
with tempfile.TemporaryDirectory() as clone:
    def git(*args):
        subprocess.run(["git", "-c", "user.email=forge@example.invalid", "-c", "user.name=Forge",
                        *args], cwd=clone, check=True, capture_output=True)
    git("clone", "-q", str(control / "remote.git"), ".")
    git("merge", "--no-ff", "-q", "-m", f"Merge {branch}", f"origin/{branch}")
    git("push", "-q", "origin", "HEAD:main")
with (control / "merged.log").open("a") as stream:
    stream.write(branch + "\\n")
"""
ACCEPT = """\
import sys
from pathlib import Path
name = sys.argv[1]
if not Path(name).is_file() or Path(name).read_text() != "ready\\n":
    raise SystemExit(f"{name} is not ready")
"""


def item(key, name, needs=()):
    return {"id": key, "brief": f"Create {name} containing 'ready'.",
            "check": [PY, "check.py", name], "files": [name], "needs": list(needs)}


class ProgramTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.control = Path(temp.name)
        self.root = self.control / "repo"
        self.root.mkdir()
        for name, text in (("fake.py", FAKE_LAUNCHER), ("publish.py", PUBLISH),
                           ("merge.py", MERGE)):
            (self.control / name).write_text(text)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main",
                        str(self.control / "remote.git")], check=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "program@example.invalid")
        self.git("config", "user.name", "Program Test")
        self.git("remote", "add", "origin", str(self.control / "remote.git"))
        (self.root / ".gitignore").write_text("_workspace/\n")
        (self.root / "check.py").write_text(ACCEPT)
        (self.root / "accept_e01.py").write_text(ACCEPT.replace("sys.argv[1]", "'a.txt'"))
        (self.root / "accept_e02.py").write_text(ACCEPT.replace("sys.argv[1]", "'b.txt'"))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("push", "-q", "origin", "main")
        self.plans({"E01": {"items": [item("T1", "a.txt")]},
                    "E02": {"items": [item("T1", "b.txt"), item("T2", "c.txt", ["T1"])]}})

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True,
                              text=True).stdout

    def plans(self, plans):
        (self.control / "plans.json").write_text(json.dumps(plans))

    def roadmap(self, modes=("auto", "auto"), **extra):
        epics = [
            {"id": "E01", "title": "First file", "goal": "Create a.txt.", "mode": modes[0],
             "accept": [[PY, "accept_e01.py"]], "gate_files": ["check.py", "accept_e01.py"]},
            {"id": "E02", "title": "Second files", "goal": "Create b.txt and c.txt.",
             "mode": modes[1], "needs": ["E01"], "accept": [[PY, "accept_e02.py"]],
             "gate_files": ["accept_e02.py"]},
        ]
        roadmap = {"program": "demo", "base": "main", "remote": "origin", "budget_seconds": 600,
                   "launcher": [PY, str(self.control / "fake.py"), "{item}", "{role}",
                                "{report}", "{prompt}"],
                   "publish": [PY, str(self.control / "publish.py"), "{branch}", "{title}",
                               "{body}"],
                   "merge": [PY, str(self.control / "merge.py"), "{branch}"],
                   "runner": {"poll_seconds": 0.05, "stall_seconds": 5}, "epics": epics}
        roadmap.update(extra)
        path = self.root / "_workspace/program/roadmap.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(roadmap, indent=2))
        return roadmap

    def program(self, *args, expect=0, script=PROGRAM):
        env = {**os.environ, "FAKE_CONTROL": str(self.control)}
        env.pop("HARNESS_RUNNER_HOLD", None)
        result = subprocess.run([PY, "-B", script, *args], cwd=self.root, capture_output=True,
                                text=True, env=env, timeout=300)
        self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def journal(self):
        path = self.root / "_workspace/program/journal.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()]

    def kinds(self, epic=None):
        return [r["kind"] for r in self.journal() if epic is None or r.get("epic") == epic]

    def calls(self):
        path = self.control / "calls.log"
        return path.read_text().splitlines() if path.exists() else []

    def snapshot(self):
        home = self.root / "_workspace/program"
        return {p: p.read_bytes() for p in (home / "journal.jsonl", home / "brief.md")
                if p.exists()}

    def remote_git(self, *args):
        # --git-dir: the owner's safe.bareRepository=explicit refuses a bare cwd.
        return subprocess.run(["git", "--git-dir", str(self.control / "remote.git"), *args],
                              capture_output=True, text=True)

    def remote_main(self):
        return self.remote_git("rev-parse", "main").stdout.strip()

    def test_auto_program_merges_each_epic_through_its_own_pull_request(self):
        self.roadmap()
        self.assertEqual(self.program("freeze")["epics"], ["E01", "E02"])
        result = self.program("wake")
        self.assertEqual(result["action"], "complete", result)
        self.assertEqual((self.control / "merged.log").read_text().split(),
                         ["epic/E01", "epic/E02"])
        self.assertEqual((self.control / "published.log").read_text().splitlines(),
                         ["epic/E01 E01: First file", "epic/E02 E02: Second files"])
        # Just-in-time expansion: E02 was planned only after E01 reached the base.
        self.assertEqual((self.control / "seen.log").read_text().split("\n")[:2],
                         ["E01 a.txt=False", "E02 a.txt=True"])
        self.assertEqual([line.split()[1] for line in self.calls()],
                         ["planner", "implementer", "reviewer", "planner", "implementer",
                          "implementer", "reviewer"])
        journal = self.journal()
        for epic in ("E01", "E02"):
            self.assertEqual([k for k in self.kinds(epic) if k in (
                "start", "expand", "prepare", "accept", "certified", "archive", "publish",
                "merged")], ["start", "expand", "prepare", "accept", "certified", "archive",
                             "publish", "merged"])
            merged = next(r for r in journal if r["kind"] == "merged" and r["epic"] == epic)
            certified = next(r for r in journal if r["kind"] == "certified" and r["epic"] == epic)
            self.assertEqual((merged["by"], merged["revision"]), ("program", certified["revision"]))
            ledger = self.root / f"_workspace/program/{epic}/state/evolution.jsonl"
            first = json.loads(ledger.read_text().splitlines()[0])
            self.assertEqual((first["program"], first["epic"], first["mode"]),
                             ("demo", epic, "auto"))
        accept = next(r for r in journal if r["kind"] == "accept" and r["epic"] == "E02")
        self.assertEqual([r["epic"] for r in accept["results"]], ["E01", "E02"])
        certified = [r for r in journal if r["kind"] == "certified"]
        main = self.remote_main()
        self.assertTrue(all(self.remote_git("merge-base", "--is-ancestor", r["revision"],
                                            main).returncode == 0 for r in certified))
        self.assertFalse(any((self.root / "_workspace" / name).exists()
                             for name in ("evolution.jsonl", "runner", "audit", "tasks")))
        before = self.snapshot()
        self.assertEqual(self.program("wake")["action"], "complete")
        self.assertEqual(self.snapshot(), before)
        status = self.program("status")
        self.assertEqual([e["phase"] for e in status["epics"]], ["merged", "merged"])
        self.assertGreater(status["budget"]["spent_seconds"], 0)

    def test_human_gate_waits_for_the_owner_and_cumulative_failure_stops(self):
        self.roadmap(modes=("human-gate", "auto"))
        self.program("freeze")
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "waiting", result)
        self.assertIn("https://forge.invalid/pull/epic/E01", result["reason"])
        brief = (self.root / "_workspace/program/brief.md").read_text()
        self.assertIn("merge commit", brief)
        self.assertIn("| E01 | human-gate | publish |", brief)
        self.assertFalse((self.control / "merged.log").exists())
        before, calls = self.snapshot(), self.calls()
        self.assertEqual(self.program("wake", expect=3)["action"], "waiting")
        self.assertEqual((self.snapshot(), self.calls()), (before, calls))
        # E02's implementer will break E01's a.txt; the owner merges E01 now.
        (self.control / "break-a").write_text("")
        subprocess.run([PY, self.control / "merge.py", "epic/E01"], check=True,
                       env={**os.environ, "FAKE_CONTROL": str(self.control)})
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "needs-owner", result)
        self.assertIn("cumulative verification failed", result["reason"])
        self.assertIn("E01", result["reason"])
        merged = next(r for r in self.journal() if r["kind"] == "merged")
        self.assertEqual((merged["epic"], merged["by"]), ("E01", "owner"))
        self.assertNotIn("certified", self.kinds("E02"))
        self.assertEqual(subprocess.run(["git", "ls-remote", "--heads", "origin", "epic/E02"],
                                        cwd=self.root, capture_output=True,
                                        text=True).stdout, "")

    def test_reviewer_rejection_stops_without_paying_for_another_review(self):
        self.roadmap()
        self.program("freeze")
        (self.control / "reject-E01").write_text("")
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "review-rejected", result)
        self.assertIn("weak test", (self.root / "_workspace/program/brief.md").read_text())
        before, calls = self.snapshot(), self.calls()
        self.program("wake", expect=3)
        self.assertEqual((self.snapshot(), self.calls()), (before, calls))
        self.assertFalse((self.control / "published.log").exists())
        # A fix on the epic branch is a new revision, so it is reviewed again.
        (self.control / "reject-E01").unlink()
        (self.root / "notes.txt").write_text("addressed\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "address review")
        self.assertEqual(self.program("wake")["action"], "complete")

    def roles(self, epic="E01"):
        return [role for key, role in map(str.split, self.calls())
                if key.split("-")[0] == epic]

    def test_a_fix_round_turns_a_rejection_into_a_merge_without_the_owner(self):
        self.roadmap(review_rounds=2)
        self.program("freeze")
        (self.control / "reject-times-E01").write_text("1")
        result = self.program("wake")
        self.assertEqual(result["action"], "complete", result)
        self.assertEqual(self.roles(), ["planner", "implementer", "reviewer", "fixer",
                                        "reviewer"])
        self.assertIn("- weak test", (self.control / "fixer-prompts.log").read_text())
        journal = [r for r in self.journal() if r.get("epic") == "E01"]
        rejected, approved = [r for r in journal if r["kind"] == "review"]
        (fix,) = [r for r in journal if r["kind"] == "fix"]
        self.assertEqual((rejected["approved"], approved["approved"]), (False, True))
        self.assertEqual((fix["round"], fix["review"], fix["revision"], fix["findings"]),
                         (1, rejected["id"], rejected["revision"], ["weak test"]))
        # The fixed revision is accepted, audited and reviewed afresh before it is certified.
        certified = next(r for r in journal if r["kind"] == "certified")
        self.assertEqual((approved["revision"], certified["revision"]), (fix["fixed"],) * 2)
        self.assertTrue(any(r["kind"] == "accept" and r["revision"] == fix["fixed"]
                            and r["passed"] for r in journal))
        self.assertTrue(any(r["kind"] == "spend" and r["role"] == "fixer" for r in journal))
        body = (self.root / "_workspace/program/E01/pr.md").read_text()
        self.assertIn("### Review rounds (1 before approval)", body)
        self.assertIn(f"- Round 1: rejected `{fix['revision'][:12]}` with 1 finding(s); the "
                      f"fixer committed `{fix['fixed'][:12]}`", body)
        self.assertIn("strengthened the weak test", body)

    def test_review_rounds_stop_after_the_last_paid_fixer(self):
        self.roadmap(review_rounds=2)
        self.program("freeze")
        (self.control / "reject-E01").write_text("")
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "review-rejected", result)
        self.assertIn("2 of 2 fix rounds used", result["reason"])
        self.assertEqual(self.roles(), ["planner", "implementer", "reviewer", "fixer",
                                        "reviewer", "fixer", "reviewer"])
        fixes = [r for r in self.journal() if r["kind"] == "fix"]
        self.assertEqual([(r["round"], bool(r["fixed"])) for r in fixes], [(1, True), (2, True)])
        reviews = [r["revision"] for r in self.journal() if r["kind"] == "review"]
        self.assertEqual(len(set(reviews)), 3)
        self.assertIn("Review rounds (2 of 2):",
                      (self.root / "_workspace/program/brief.md").read_text())
        before, calls = self.snapshot(), self.calls()
        self.assertEqual(self.program("wake", expect=3)["reason"], result["reason"])
        self.assertEqual((self.snapshot(), self.calls()), (before, calls))
        self.assertFalse((self.control / "published.log").exists())

    def test_a_fixer_that_breaks_the_rules_stops_before_anything_else_is_paid(self):
        self.roadmap(review_rounds=2)
        self.program("freeze")
        (self.control / "reject-E01").write_text("")
        (self.control / "fixer-edits-gate").write_text("")
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "review-rejected", result)
        self.assertIn("the fixer (round 1 of 2) edited protected files: check.py",
                      result["reason"])
        fix = next(r for r in self.journal() if r["kind"] == "fix")
        self.assertEqual((fix["fixed"], fix["problem"]),
                         (None, "edited protected files: check.py"))
        before, calls = self.snapshot(), self.calls()
        self.assertEqual(self.program("wake", expect=3)["reason"], result["reason"])
        self.assertEqual((self.snapshot(), self.calls()), (before, calls))
        self.assertEqual(self.roles().count("fixer"), 1)

    def test_putting_the_branch_back_after_a_failed_fixer_pays_for_nothing(self):
        self.roadmap(review_rounds=2)
        self.program("freeze")
        (self.control / "reject-E01").write_text("")
        (self.control / "fixer-leaves-branch").write_text("")
        result = self.program("wake", expect=3)
        self.assertIn("the fixer (round 1 of 2) left epic/E01", result["reason"])
        self.assertEqual(self.program("wake", expect=3)["action"], "inconsistent")
        self.git("checkout", "-q", "epic/E01")
        kinds, calls = self.kinds(), self.calls()
        self.assertEqual(self.program("wake", expect=3)["reason"], result["reason"])
        self.assertEqual((self.kinds(), self.calls()), (kinds + ["stop"], calls))
        self.program("retry", "--decision", "try the next round")
        self.assertIn("the fixer (round 2 of 2) left epic/E01",
                      self.program("wake", expect=3)["reason"])
        self.assertEqual(self.roles().count("fixer"), 2)

    def test_budget_exhaustion_stops_cleanly(self):
        self.roadmap(budget_seconds=2)
        self.program("freeze")
        (self.control / "slow-planner").write_text("")
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "exhausted", result)
        spend = next(r for r in self.journal() if r["kind"] == "spend")
        self.assertEqual(spend["outcome"], "timeout")
        calls = self.calls()
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "exhausted")
        self.assertEqual(self.calls(), calls)
        self.assertIn("budget", (self.root / "_workspace/program/brief.md").read_text())

    def test_consolidation_is_due_between_epics_until_acknowledged(self):
        self.roadmap(consolidation={"every": 1})
        self.program("freeze")
        self.program("acknowledge", "--decision", "nothing due", expect=2)
        result = self.program("wake", expect=3)
        self.assertEqual((result["action"], result["epic"]), ("consolidate", "E02"))
        self.assertIn("merged", self.kinds("E01"))
        self.assertNotIn("start", self.kinds("E02"))
        self.assertEqual(self.program("acknowledge", "--decision", "hardened checks")["after"],
                         "E01")
        self.assertEqual(self.program("wake")["action"], "complete")

    def test_changed_roadmap_or_gate_file_stops_and_hold_writes_nothing(self):
        roadmap = self.roadmap()
        self.program("freeze")
        roadmap["epics"][0]["goal"] = "Something else."
        path = self.root / "_workspace/program/roadmap.json"
        frozen = path.read_text()
        path.write_text(json.dumps(roadmap))
        self.assertEqual(self.program("wake", expect=3)["action"], "roadmap-changed")
        path.write_text(frozen)
        (self.root / "accept_e01.py").write_text("print('weakened')\n")
        self.git("commit", "-qam", "weaken")
        self.git("push", "-q", "origin", "main")
        self.assertEqual(self.program("wake", expect=3)["action"], "gate-changed")
        self.git("checkout", "-q", "main")
        self.program("hold", "--reason", "owner pause")
        self.assertTrue((self.root / "_workspace/runner/HOLD").exists())
        before = self.snapshot()
        self.assertEqual(self.program("wake")["action"], "hold")
        self.assertEqual(self.snapshot(), before)

    def test_freeze_rejects_unsafe_roadmaps(self):
        roadmap = self.roadmap()
        path = self.root / "_workspace/program/roadmap.json"
        cases = [
            ({"launcher": [PY, "fake.py", "-p {prompt}"]}, "{prompt}"),
            ({"merge": None}, "merge command"),
            ({"epics": [{**roadmap["epics"][0], "items": [item("T1", "check.py")]}]},
             "protected acceptance file"),
            ({"epics": [{**roadmap["epics"][0], "gate_files": ["missing.py"]}]}, "commit"),
            ({"epics": roadmap["epics"][::-1]}, "earlier epics"),
            ({"review_rounds": True}, "review_rounds"),
            ({"review_rounds": -1}, "review_rounds"),
        ]
        for change, message in cases:
            broken = {**roadmap, **change}
            if broken.get("merge") is None:
                broken.pop("merge")
            path.write_text(json.dumps(broken))
            result = self.program("freeze", expect=2)
            self.assertIn(message, result["reason"])
        path.write_text(json.dumps(roadmap))
        self.program("freeze")
        self.assertTrue(self.program("freeze")["unchanged"])
        later = {**roadmap, "budget_seconds": 900}
        path.write_text(json.dumps(later))
        self.assertIn("--decision", self.program("freeze", expect=2)["reason"])
        self.assertEqual(self.program("freeze", "--decision", "more time")["action"], "frozen")

    def test_a_worker_without_a_report_is_paid_once_until_the_owner_retries(self):
        self.roadmap()
        self.program("freeze")
        (self.control / "silent-E01").write_text("")
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "needs-owner", result)
        self.assertIn("wrote no JSON report", result["reason"])
        before, calls = self.snapshot(), self.calls()
        self.assertEqual(self.program("wake", expect=3)["reason"], result["reason"])
        self.assertEqual((self.snapshot(), self.calls()), (before, calls))
        (self.control / "silent-E01").unlink()
        self.program("retry", "--decision", "reviewer launcher fixed")
        self.assertEqual(self.program("wake")["action"], "complete")
        self.assertEqual([c.split()[1] for c in self.calls()].count("reviewer"), 3)

    def test_raising_the_budget_resumes_an_epic_the_runner_exhausted(self):
        roadmap = self.roadmap(budget_seconds=3)
        self.program("freeze")
        (self.control / "slow-implementer").write_text("")
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "exhausted", result)
        self.assertIn("runner", result["reason"])
        (self.control / "slow-implementer").unlink()
        path = self.root / "_workspace/program/roadmap.json"
        path.write_text(json.dumps({**roadmap, "budget_seconds": 600}))
        self.program("freeze", "--decision", "more time for E01")
        self.assertEqual(self.program("wake")["action"], "complete")
        ledger = self.root / "_workspace/program/E01/state/evolution.jsonl"
        raised = [json.loads(line) for line in ledger.read_text().splitlines()
                  if json.loads(line)["op"] == "budget"]
        self.assertEqual(len(raised), 1)
        self.assertGreater(raised[0]["budget_seconds"], 500)

    def test_an_unfinished_publish_is_never_rerun_blindly(self):
        self.roadmap()
        self.program("freeze")
        (self.control / "publish-fail").write_text("")
        result = self.program("wake", expect=3)
        self.assertIn("publish failed", result["reason"])
        attempts = (self.control / "publish-attempts.log").read_text()
        before = self.snapshot()
        self.assertEqual(self.program("wake", expect=3)["reason"], result["reason"])
        self.assertEqual(self.snapshot(), before)
        # A crash between the request and its outcome leaves only the request.
        journal = self.root / "_workspace/program/journal.jsonl"
        lines = journal.read_text().splitlines(keepends=True)
        request = max(n for n, line in enumerate(lines) if '"publish-request"' in line)
        journal.write_text("".join(lines[:request + 1]))
        self.assertIn("did not finish", self.program("wake", expect=3)["reason"])
        self.assertEqual((self.control / "publish-attempts.log").read_text(), attempts)
        # The owner merges the pull request that the failed publish may have opened.
        (self.control / "publish-fail").unlink()
        subprocess.run([PY, self.control / "merge.py", "epic/E01"], check=True,
                       env={**os.environ, "FAKE_CONTROL": str(self.control)})
        self.assertEqual(self.program("wake")["action"], "complete")
        merged = next(r for r in self.journal() if r["kind"] == "merged" and r["epic"] == "E01")
        self.assertEqual(merged["by"], "owner")

    def test_a_merged_epics_gate_can_be_repinned_between_epics_only(self):
        self.roadmap(modes=("human-gate", "auto"), consolidation={"every": 1})
        self.program("freeze")
        self.assertEqual(self.program("wake", expect=3)["action"], "waiting")
        self.git("checkout", "-q", "main")
        with (self.root / "accept_e01.py").open("a") as stream:
            stream.write("# owner: tightened after review\n")
        self.git("commit", "-qam", "owner: tighten E01 gate")
        self.git("push", "-q", "origin", "main")
        reason = self.program("freeze", "--decision", "tighten", expect=2)["reason"]
        self.assertIn("E01 is in progress", reason)
        subprocess.run([PY, self.control / "merge.py", "epic/E01"], check=True,
                       env={**os.environ, "FAKE_CONTROL": str(self.control)})
        self.assertEqual(self.program("wake", expect=3)["action"], "consolidate")
        self.program("acknowledge", "--decision", "reviewed")
        self.assertEqual(self.program("wake", expect=3)["action"], "gate-changed")
        self.assertEqual(self.program("freeze", "--decision", "tightened E01 gate")["action"],
                         "frozen")
        self.assertEqual(self.program("wake")["action"], "complete")

    def test_a_partial_install_stops_before_anything_runs(self):
        partial = self.control / "partial"
        partial.mkdir()
        for path in SCRIPTS.glob("*.py"):
            if path.name != "visualizer.py":
                (partial / path.name).write_bytes(path.read_bytes())
        self.roadmap()
        self.assertIn("visualizer.py",
                      self.program("freeze", expect=2, script=partial / "program.py")["reason"])
        self.program("freeze")
        result = self.program("wake", expect=3, script=partial / "program.py")
        self.assertIn("install visualizer.py", result["reason"])
        self.assertEqual((self.calls(), self.kinds()), ([], ["freeze", "stop"]))

    def test_committed_harness_state_stops_before_any_review(self):
        self.roadmap()
        self.program("freeze")
        (self.control / "track-state").write_text("")
        result = self.program("wake", expect=3)
        self.assertEqual(result["action"], "needs-owner", result)
        self.assertIn("_workspace/worker-reports/", result["reason"])
        self.assertNotIn("accept", self.kinds("E01"))
        self.assertNotIn("reviewer", " ".join(self.calls()))
        (self.control / "track-state").unlink()
        self.git("rm", "-r", "-q", "--cached", "--", "_workspace/worker-reports")
        self.git("commit", "-q", "-m", "untrack harness state")
        self.assertEqual(self.program("wake")["action"], "complete")
        self.assertEqual(self.remote_git("ls-tree", "-r", "--name-only", "main",
                                         "_workspace").stdout, "")


if __name__ == "__main__":
    unittest.main()
