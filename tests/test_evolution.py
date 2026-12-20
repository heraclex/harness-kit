import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/harness/scripts/evolution.py"
CHECK = (sys.executable, "check.py")


class EvolutionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / "_workspace/evolution.jsonl"
        (self.root / "check.py").write_text(
            "from pathlib import Path\n"
            "if Path('result').read_text() != 'ok': raise SystemExit('missing contract')\n",
            encoding="utf-8",
        )
        (self.root / "result").write_text("ok", encoding="utf-8")

    def cli(self, *args, error=None):
        # A new process each time: no in-memory state survives a handoff.
        result = subprocess.run(
            [sys.executable, SCRIPT, *args], cwd=self.root, text=True, capture_output=True
        )
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def start(self, item):
        self.cli("start", item, "--", *CHECK)

    def finding(self, item, evidence, category="contract", gate="review"):
        return self.cli("fail", item, "--gate", gate, "--class", category, "--evidence", evidence)

    def finish(self, item, **kwargs):
        self.cli("finish", item, "--evidence", "QA + review: report.txt", "--", *CHECK, **kwargs)

    def test_reworded_findings_escalate_without_resetting_on_restart(self):
        self.start("A")
        for evidence, action in [
            ("client expected list", "fix"),
            ("response has extra wrapper", "challenge"),
            ("schema probe still fails", "council"),
            ("consumer cannot decode payload", "escalate"),
        ]:
            self.assertEqual(self.finding("A", evidence)["action"], action)
        self.cli("start", "A", "--", *CHECK, error="already started")
        self.finish("A", error="escalate")
        self.assertEqual(self.cli("status")["items"]["A"]["action"], "escalate")
        self.cli("resume", "A", "--decision", "owner approved revised approach")
        self.finish("A")
        self.start("B")
        self.finding("B", "wrong type at seam", gate="qa")
        status = self.cli("status")
        self.assertEqual(status["items"]["B"]["action"], "fix")
        self.assertEqual(status["classes"]["contract"]["failures"], 5)
        self.assertEqual(status["candidates"], ["contract"])
        self.assertEqual(status["first_pass"], 0)
        self.assertEqual(status["finished"], 1)

    def test_issue_cap_survives_pause_and_different_classes(self):
        self.start("A")
        for i in range(7):
            self.finding("A", f"case {i}", f"check-{i}")
        self.cli("pause", "A", "--reason", "quota reached; next step in notes")
        self.finish("A", error="paused")
        self.cli("resume", "A", "--decision", "quota restored")
        self.assertEqual(self.finding("A", "one more")["action"], "escalate")

    def test_lesson_recurrence_without_a_second_item_and_no_mid_run_edits(self):
        self.start("A")
        self.finding("A", "first report")
        lesson = ("lesson", "contract", "--role", "builder", "--rule", "Compare serialized values.")
        self.cli(*lesson, error="run boundary")
        self.cli("pause", "A", "--reason", "review boundary")
        self.cli(*lesson)
        self.cli("resume", "A", "--decision", "continue")
        self.assertEqual(self.finding("A", "new report", gate="qa")["action"], "challenge")
        status = self.cli("status")
        self.assertEqual(status["candidates"], ["contract"])
        self.assertEqual(status["gates"], {"review": 1, "qa": 1})

    def test_completion_requires_original_passing_check_and_evidence(self):
        self.cli("status")
        self.assertFalse(self.log.exists())
        self.start("A")
        before = self.log.read_bytes()
        self.cli("finish", "A", "--evidence", " ", "--", *CHECK, error="blank")
        self.cli("finish", "A", "--evidence", "ok", "--", sys.executable, "-V", error="changed")
        self.assertEqual(self.log.read_bytes(), before)
        (self.root / "result").write_text("bad", encoding="utf-8")
        self.finish("A", error="missing contract")
        self.assertEqual(self.cli("status")["items"]["A"]["action"], "classify")
        self.finish("A", error="classify")
        self.finding("A", "check.py:2", gate="acceptance")
        (self.root / "result").write_text("ok", encoding="utf-8")
        self.finish("A")
        self.finish("A", error="done")
        self.start("B")
        self.finish("B")
        self.assertEqual(self.cli("status")["first_pass"], 1)

    def test_only_a_proven_enforcer_replaces_prose_and_regression_reopens_it(self):
        self.start("A")
        self.finding("A", "test wrapper")
        self.finish("A")
        self.cli("lesson", "contract", "--role", "builder", "--rule", "Check both ends.")
        self.assertEqual(self.cli("brief", "qa"), [])
        self.assertEqual(self.cli("brief", "builder")[0]["rule"], "Check both ends.")
        self.cli("lesson", "contract", "--role", "qa", "--rule", "Verify the consumer contract.")
        self.assertEqual(self.cli("brief", "qa")[0]["rule"], "Verify the consumer contract.")

        bad = self.root / "replay"
        bad.mkdir()
        (bad / "check.py").write_bytes((self.root / "check.py").read_bytes())
        promote = (
            "promote", "contract", "--bad", "replay", "--enforcer", "check.py",
            "--expect", "missing contract", "--", *CHECK,
        )
        self.cli(*promote, error="expected failure")  # Missing fixture is not the bug.
        (bad / "result").write_text("ok", encoding="utf-8")
        self.cli(*promote, error="expected failure")  # A vacuous check is not proof.
        (bad / "result").write_text("bad", encoding="utf-8")
        (self.root / "result").write_text("bad", encoding="utf-8")
        self.cli(*promote, error="missing contract")
        self.assertTrue(self.cli("brief", "builder"))
        (self.root / "result").write_text("ok", encoding="utf-8")
        self.cli(*promote)
        self.assertEqual(self.cli("brief", "builder"), [])
        self.assertEqual(self.cli("brief", "qa"), [])
        self.assertEqual(self.cli("status")["classes"]["contract"]["enforcer"], list(CHECK))
        self.start("B")
        self.finding("B", "escaped the check")
        status = self.cli("status")
        self.assertEqual(status["classes"]["contract"]["state"], "regressed")
        self.assertEqual(status["candidates"], ["contract"])

    def test_briefs_are_bounded_and_corrupt_history_cannot_reset_budgets(self):
        self.start("A")
        for i in range(6):
            self.finding("A", f"case {i}", f"check-{i}")
        self.finish("A")
        for i in range(6):
            self.cli("lesson", f"check-{i}", "--role", "qa", "--rule", f"Probe {i}")
        self.assertEqual(
            [x["rule"] for x in self.cli("brief", "qa")],
            [f"Probe {i}" for i in reversed(range(1, 6))],
        )
        with self.log.open("ab") as stream:
            stream.write(b'{"event":')
        before = self.log.read_bytes()
        self.cli("start", "B", "--", *CHECK, error="line")
        self.assertEqual(self.log.read_bytes(), before)

    def test_promote_accepts_exit_code_two_with_prefixed_expected_text(self):
        self.start("A")
        self.finding("A", "first report")
        self.finish("A")
        code = (
            "from pathlib import Path\n"
            "import sys\n"
            "if Path('result').read_text() != 'ok':\n"
            "    print('check.py:3: missing contract')\n"
            "    raise SystemExit(2)\n"
        )
        (self.root / "check.py").write_text(code, encoding="utf-8")
        bad = self.root / "bad"
        bad.mkdir()
        (bad / "check.py").write_text(code, encoding="utf-8")
        (bad / "result").write_text("broken", encoding="utf-8")
        result = self.cli(
            "promote", "contract", "--bad", "bad", "--enforcer", "check.py",
            "--expect-contains", "missing contract", "--", *CHECK,
        )
        self.assertEqual(result["state"], "enforced")

    def test_promote_rejects_traceback_source_quotes_for_both_expect_modes(self):
        self.start("A")
        self.finding("A", "first report")
        self.finish("A")
        code = (
            "from pathlib import Path\n"
            "if Path('result').read_text() != 'ok':\n"
            "    raise RuntimeError('missing contract')\n"
        )
        (self.root / "check.py").write_text(code, encoding="utf-8")
        bad = self.root / "bad"
        bad.mkdir()
        (bad / "check.py").write_text(code, encoding="utf-8")
        (bad / "result").write_text("broken", encoding="utf-8")
        for option, expected in (
            ("--expect", "    raise RuntimeError('missing contract')"),
            ("--expect-contains", "missing contract"),
        ):
            with self.subTest(option=option):
                self.cli(
                    "promote", "contract", "--bad", "bad", "--enforcer", "check.py",
                    option, expected, "--", *CHECK, error="did not reproduce expected failure",
                )

    def test_promote_rejects_mismatched_enforcer_before_running_bad_fixture(self):
        self.start("A")
        self.finding("A", "first report")
        self.finish("A")
        bad = self.root / "bad"
        bad.mkdir()
        (bad / "result").write_text("broken", encoding="utf-8")
        (bad / "check.py").write_text(
            "from pathlib import Path\n"
            "if Path('result').read_text() != 'ok': raise SystemExit('missing contract')\n"
            "Path('marker').write_text('ran')\n",
            encoding="utf-8",
        )
        self.cli(
            "promote", "contract", "--bad", "bad", "--enforcer", "check.py",
            "--expect", "missing contract", "--", *CHECK,
            error="enforcer differs between project and bad fixture",
        )
        self.assertFalse((bad / "marker").exists())

    def test_promote_rejects_command_not_found_and_signal_exit_codes(self):
        self.start("A")
        self.finding("A", "first report")
        self.finish("A")
        code = (
            "from pathlib import Path\n"
            "import os\n"
            "import signal\n"
            "import sys\n"
            "if Path('result').read_text() != 'ok':\n"
            "    print('missing contract')\n"
            "    status = int(Path('exit-code').read_text())\n"
            "    if status < 0: os.kill(os.getpid(), signal.SIGTERM)\n"
            "    raise SystemExit(status)\n"
        )
        (self.root / "check.py").write_text(code, encoding="utf-8")
        bad = self.root / "bad"
        bad.mkdir()
        (bad / "check.py").write_text(code, encoding="utf-8")
        (bad / "result").write_text("broken", encoding="utf-8")
        for status in (0, 126, 127, -signal.SIGTERM):
            if status < 0 and os.name != "posix":
                continue
            with self.subTest(status=status):
                (bad / "exit-code").write_text(str(status), encoding="utf-8")
                self.cli(
                    "promote", "contract", "--bad", "bad", "--enforcer", "check.py",
                    "--expect", "missing contract", "--", *CHECK,
                    error=f"did not reproduce expected failure: exit {status}",
                )
