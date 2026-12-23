import json
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/harness/scripts/worktree_eval.py"
SKILL = ".claude/skills/notes"
FAKE_AGENT = """\
import subprocess, sys
from pathlib import Path
prompt = sys.argv[1]
skill = Path(".claude/skills/notes/SKILL.md")
rules = skill.read_text().splitlines() if skill.exists() else []
if "release notes" in prompt or "trigger: always" in rules:
    print("Read .claude/skills/notes/SKILL.md")
    for rule in rules:
        if rule.startswith("write: "):
            name, content = rule[7:].split(" ", 1)
            Path(name).write_text(content.replace("\\\\n", "\\n"))
            print(f"Edited {name}")
        if rule.startswith("run: "):
            print("$ " + rule[5:])
            print(subprocess.run(rule[5:].split(), capture_output=True, text=True).stdout)
if "typo" in prompt:
    Path("README.md").write_text(Path("README.md").read_text().replace("teh", "the"))
    print("Edited README.md")
"""
LINGER = """\
import subprocess, sys, time
from pathlib import Path
if sys.argv[1] == "child":
    time.sleep(1)
    Path(sys.argv[2]).touch()
else:
    subprocess.Popen([sys.executable, __file__, "child", sys.argv[2]],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("ready", flush=True)
    time.sleep(float(sys.argv[1]))
"""
GOOD = "---\nname: notes\n---\nwrite: NOTES.md ## Unreleased\\n- entry\\n\n"


class WorktreeEvalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.control = Path(temp.name).resolve()
        self.root = self.control / "repo"
        (self.root / SKILL).mkdir(parents=True)
        (self.root / SKILL / "SKILL.md").write_text(GOOD)
        (self.root / "README.md").write_text("teh project\n")
        (self.root / ".gitignore").write_text("_workspace/\n")
        for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@example.invalid"),
                     ("config", "user.name", "T"), ("add", "-A"), ("commit", "-q", "-m", "base")):
            self.git(*args)
        (self.control / "agent.py").write_text(FAKE_AGENT)
        self.suite_dir = self.root / "_workspace/suite"
        (self.suite_dir / "probes").mkdir(parents=True)
        (self.suite_dir / "probes/notes.py").write_text(
            "from pathlib import Path\n"
            "assert Path('NOTES.md').read_text() == '## Unreleased\\n- entry\\n', 'wrong notes'\n")
        (self.suite_dir / "probes/readme.py").write_text(
            "from pathlib import Path\nassert 'teh' not in Path('README.md').read_text()\n")
        self.snapshot("current", GOOD)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True,
                              text=True).stdout

    def snapshot(self, name, text):
        (self.suite_dir / name).mkdir(exist_ok=True)
        (self.suite_dir / name / "SKILL.md").write_text(text)

    def suite(self, candidate, **extra):
        self.snapshot("candidate", candidate)
        suite = {"skill": SKILL, "current": "current", "candidate": "candidate",
                 "launcher": [sys.executable, str(self.control / "agent.py"), "{prompt}"],
                 "markers": ["Read .claude/skills/notes/SKILL.md"],
                 "tasks": [
                     {"id": "notes", "prompt": "Add release notes for the new entry",
                      "probes": [[sys.executable, "{probes}/probes/notes.py"]], "uses_skill": True},
                     {"id": "typo", "prompt": "Fix the typo in the README",
                      "probes": [[sys.executable, "{probes}/probes/readme.py"]],
                      "uses_skill": False}],
                 "trials": 1, "min_net_wins": 0, "timeout": 30, **extra}
        (self.suite_dir / "suite.json").write_text(json.dumps(suite))
        return "_workspace/suite/suite.json"

    def evaluate(self, path, code=None, live=True):
        args = [sys.executable, "-B", SCRIPT, path] + (["--live", "--max-runs", "4"] if live else [])
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True)
        if code is not None:
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout.startswith("{") else result

    def test_seeded_skill_regression_fails_the_probes(self):
        report = self.evaluate(self.suite(GOOD.replace("Unreleased", "Changes")), code=1)
        self.assertEqual(report["decision"], "reject")
        self.assertEqual(report["reason"], "candidate failed probes in pairs ['1']")
        self.assertEqual(self.git("worktree", "list").count("\n"), 1)
        pairs = json.loads((Path(report["directory"]) / "report.json").read_text())["pair_results"]
        candidate = pairs[0]["arms"]["candidate"]
        self.assertEqual((candidate["skill_used"], candidate["probes"][0]["tail"]),
                         (True, "AssertionError: wrong notes"))
        transcripts = sorted((Path(report["directory"]) / "transcripts").iterdir())
        self.assertEqual(len(transcripts), 4)

    def test_over_triggering_on_a_negative_control_is_a_failure(self):
        report = self.evaluate(self.suite(GOOD + "trigger: always\n"), code=1)
        self.assertEqual(report["decision"], "reject")
        self.assertEqual(report["reason"], "candidate failed probes in pairs ['2']")
        self.assertEqual(len(report["over_triggered"]), 1)

    def test_contaminated_or_unattributable_pairs_are_rejected(self):
        report = self.evaluate(self.suite(GOOD + "run: git log --oneline -1\n"), code=1)
        self.assertEqual((report["decision"], report["valid"]), ("inconclusive", 1))
        self.assertEqual(len(report["contaminated"]), 1)
        report = self.evaluate(self.suite(GOOD + "\n", markers=["notes/NEVER.md"]), code=1)
        self.assertEqual((report["decision"], report["reason"]),
                         ("inconclusive", "rejected 1 invalid pairs"))

    def test_clean_candidate_passes_and_unchanged_control_is_inconclusive(self):
        report = self.evaluate(self.suite(GOOD + "\n"), code=0)
        self.assertEqual((report["decision"], report["valid"], report["contaminated"]),
                         ("accept", 2, []))
        self.assertIsNotNone(report["verbosity"]["candidate_to_current"])
        report = self.evaluate(self.suite(GOOD), code=1)
        self.assertTrue(report["reason"].startswith("unchanged control"))

    def test_preview_and_refusals_write_nothing(self):
        path = self.suite(GOOD)
        self.assertEqual(self.evaluate(path, code=0, live=False)["runs"], 4)
        suite = json.loads((self.suite_dir / "suite.json").read_text())
        suite["tasks"][0]["prompt"] = "Compare the candidate notes"
        (self.suite_dir / "suite.json").write_text(json.dumps(suite))
        self.assertIn("organic prompt", self.evaluate(path, live=False).stderr)
        suite["tasks"] = suite["tasks"][:1]
        suite["tasks"][0]["prompt"] = "Add release notes"
        (self.suite_dir / "suite.json").write_text(json.dumps(suite))
        self.assertIn("negative-control", self.evaluate(path, live=False).stderr)
        self.assertFalse((self.root / "_workspace/evaluations").exists())

    def test_no_process_outlives_a_probe_or_an_interrupted_arm(self):
        sys.path.insert(0, str(SCRIPT.parent))
        self.addCleanup(sys.path.remove, str(SCRIPT.parent))
        import worktree_eval
        script = self.control / "linger.py"
        script.write_text(LINGER)
        after_probe, after_interrupt = self.control / "after-probe", self.control / "after-stop"
        self.assertEqual(worktree_eval.probe([sys.executable, str(script), "0", str(after_probe)],
                                             self.control), {"exit": 0, "tail": "ready"})

        def interrupt(*_):
            raise KeyboardInterrupt

        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, interrupt))
        signal.setitimer(signal.ITIMER_REAL, 0.5)
        with self.assertRaises(KeyboardInterrupt):
            worktree_eval.launch([sys.executable, str(script), "30", str(after_interrupt)],
                                 self.control, self.control / "agent.log", 60)
        time.sleep(1.5)
        self.assertFalse(after_probe.exists())
        self.assertFalse(after_interrupt.exists())


if __name__ == "__main__":
    unittest.main()
