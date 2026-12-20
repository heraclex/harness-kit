import importlib.util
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
_spec = importlib.util.spec_from_file_location("evolution", SCRIPT)
evolution = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(evolution)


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

    def unittest_enforcer(self):
        self.start("A")
        self.finding("A", "first report")
        self.finish("A")
        code = (
            "import unittest\n"
            "from pathlib import Path\n"
            "if Path('broken-import').exists():\n"
            "    raise ImportError('missing contract')\n"
            "class T(unittest.TestCase):\n"
            "    def setUp(self):\n"
            "        self.assertFalse(Path('setup-broken').exists())\n"
            "    def test_contract(self):\n"
            "        value = Path('result').read_text()\n"
            "        if value == 'skip':\n"
            "            self.skipTest('skipped')\n"
            "        self.assertEqual(value, 'ok')\n"
            "    def test_other(self):\n"
            "        if Path('other-error').exists():\n"
            "            raise RuntimeError('crash elsewhere')\n"
            "        self.assertFalse(Path('other-fail').exists())\n"
            "class S(unittest.TestCase):\n"
            "    def test_contract(self):\n"
            "        pass\n"
        )
        for folder in (self.root, self.root / "bad"):
            (folder / "tests").mkdir(parents=True)
            (folder / "tests/test_x.py").write_text(code, encoding="utf-8")
        (self.root / "bad/result").write_text("broken", encoding="utf-8")
        return self.root / "bad"

    def promote_test(self, test_id="tests.test_x.T.test_contract", pattern="test_contract",
                     verbose=True, **kwargs):
        return self.cli(
            "promote", "contract", "--bad", "bad", "--enforcer", "tests/test_x.py",
            "--expect-test", test_id, "--", sys.executable, "-m", "unittest",
            "tests/test_x.py", *(["-v"] if verbose else []), "-k", pattern, **kwargs,
        )

    def test_promote_accepts_failing_unittest_and_records_the_test(self):
        self.unittest_enforcer()
        self.assertEqual(self.promote_test()["state"], "enforced")
        event = json.loads(self.log.read_text().splitlines()[-1])
        self.assertEqual((event["expect_mode"], event["expect_test"]),
                         ("test", "tests.test_x.T.test_contract"))
        self.assertEqual(self.cli("status")["classes"]["contract"]["state"], "enforced")

    def test_promote_test_mode_rejects_errors_wrong_ids_and_unproven_passes(self):
        bad = self.unittest_enforcer()
        before = self.log.read_bytes()
        for test_id in ("test_contract", "T.test_contract", "test_x.py::"):
            with self.subTest(test_id=test_id):
                self.promote_test(test_id, error="fully qualified")
        # S.test_contract shares the method name; a class id names no single test.
        for test_id in ("tests.test_x.T.test_other", "tests.test_x.S.test_contract",
                        "tests.test_x.T"):
            with self.subTest(test_id=test_id):
                self.promote_test(test_id, error="did not reproduce expected failure")
        red_cases = [
            ("result", None, "test_contract"),  # FileNotFoundError inside the test: ERROR.
            ("broken-import", "", "test_contract"),
            ("other-error", "", "test_"),
            ("other-fail", "", "test_"),
            ("setup-broken", "", "test_contract"),  # setUp assertion, body never ran.
        ]
        for name, content, pattern in red_cases:
            with self.subTest(fixture=name):
                path = bad / name
                original = path.read_text() if path.exists() else None
                if content is None:
                    path.unlink()
                else:
                    path.write_text(content, encoding="utf-8")
                if name == "setup-broken":
                    (bad / "result").write_text("ok", encoding="utf-8")
                self.promote_test(pattern=pattern, error="did not reproduce expected failure")
                if original is None:
                    path.unlink()
                else:
                    path.write_text(original, encoding="utf-8")
                (bad / "result").write_text("broken", encoding="utf-8")
        (self.root / "result").write_text("skip", encoding="utf-8")
        self.promote_test(error="fixed check did not pass")
        (self.root / "result").write_text("ok", encoding="utf-8")
        (self.root / "other-fail").write_text("", encoding="utf-8")
        self.promote_test(pattern="test_", error="fixed check did not pass")
        (self.root / "other-fail").unlink()
        # Without -v nothing proves the test ran.
        self.promote_test(verbose=False, error="did not reproduce expected failure")
        self.assertEqual(self.log.read_bytes(), before)
        self.promote_test(pattern="test_")

    UNIT_ID = "tests.test_x.T.test_contract"
    UNIT_RED = (
        "test_contract (tests.test_x.T.test_contract) ... FAIL\n\n" + "=" * 70 + "\n"
        "FAIL: test_contract (tests.test_x.T.test_contract)\n" + "-" * 70 + "\n"
        "Traceback (most recent call last):\n"
        '  File "/p/tests/test_x.py", line 9, in test_contract\n'
        "    self.assertEqual(value, 'ok')\n"
        "AssertionError: 'broken' != 'ok'\n\n" + "-" * 70 + "\n"
        "Ran 1 test in 0.001s\n\nFAILED (failures=1)\n"
    )
    CRASH = ('Traceback (most recent call last):\n  File "/p/x.py", line 1, in <module>\n'
             "ImportError: boom\n")
    NODE = "tests/test_x.py::test_contract"
    PYTEST_RED = (f"{NODE} FAILED [100%]\n=== short test summary info ===\n"
                  f"FAILED {NODE} - assert 'broken' == 'ok'\n=== 1 failed in 0.01s ===\n")
    UNIT_GREEN = ("test_contract (tests.test_x.T.test_contract) ... ok\n\n" + "-" * 70 +
                  "\nRan 1 test in 0.001s\n\nOK\n")
    PYTEST_GREEN = f"{NODE} PASSED [100%]\n=== 1 passed in 0.01s ===\n"

    def test_known_bad_output_must_show_only_the_named_test_failing_in_its_body(self):
        evolution.check_red(self.UNIT_RED, self.UNIT_ID)
        evolution.check_red(self.PYTEST_RED, self.NODE)
        refused = [
            (self.CRASH + "FAIL: test_contract (tests.test_x.T.test_contract)\n", self.UNIT_ID),
            (self.CRASH + self.UNIT_RED, self.UNIT_ID),
            (self.UNIT_RED.replace("in test_contract", "in setUp"), self.UNIT_ID),
            (self.UNIT_RED.replace("FAILED (failures=1)", "FAILED (failures=1, errors=1)"),
             self.UNIT_ID),
            (self.UNIT_RED.replace("FAILED (failures=1)", "FAILED (failures=2)"), self.UNIT_ID),
            (self.UNIT_RED.replace("Ran 1 test", "Ran 0 tests"), self.UNIT_ID),
            (self.UNIT_RED, "tests.test_x.S.test_contract"),
            (self.UNIT_RED.replace("(tests.test_x.T.test_contract)\n",
                                   "(tests.test_x.T.test_contract) (i=1)\n"), self.UNIT_ID),
            ("test_other (tests.test_x.T.test_other) ... ERROR\n" + self.UNIT_RED,
             self.UNIT_ID),
            (self.PYTEST_RED.replace("assert 'broken'", "RuntimeError: 'broken'"), self.NODE),
            (self.PYTEST_RED.replace(" - assert 'broken' == 'ok'", ""), self.NODE),
            (self.PYTEST_RED.replace("1 failed", "1 failed, 1 error"), self.NODE),
            (self.PYTEST_RED.replace("1 failed", "2 failed"), self.NODE),
            (self.PYTEST_RED + "FAILED tests/test_x.py::test_other - assert 0\n", self.NODE),
            ("ERROR tests/test_y.py - ImportError: boom\n" + self.PYTEST_RED, self.NODE),
            ("tests/test_x.py::test_other FAILED [50%]\n" + self.PYTEST_RED, self.NODE),
            (self.PYTEST_RED, "tests/test_x.py::test_contrac"),
        ]
        for output, test_id in refused:
            with self.subTest(output=output, test_id=test_id):
                with self.assertRaises(ValueError):
                    evolution.check_red(output, test_id)

    def test_fixed_output_must_show_the_named_test_passing_and_nothing_failing(self):
        evolution.check_green(self.UNIT_GREEN, self.UNIT_ID)
        evolution.check_green(self.PYTEST_GREEN, self.NODE)
        refused = [
            ("FAIL: test_other (tests.test_x.T.test_other)\n" + self.UNIT_GREEN, self.UNIT_ID),
            ("ERROR: test_other (tests.test_x.T.test_other)\n" + self.UNIT_GREEN, self.UNIT_ID),
            (self.UNIT_GREEN, "tests.test_x.S.test_contract"),
            (self.UNIT_GREEN.replace("... ok", "... skipped 'x'").replace("OK", "OK (skipped=1)"),
             self.UNIT_ID),
            (self.UNIT_GREEN.replace("\nOK\n", "\nNO TESTS RAN\n"), self.UNIT_ID),
            (self.UNIT_GREEN.replace("Ran 1 test", "Ran 0 tests"), self.UNIT_ID),
            (self.PYTEST_GREEN + "FAILED tests/test_x.py::test_other - assert 0\n", self.NODE),
            (self.PYTEST_GREEN.replace("1 passed", "1 passed, 1 error"), self.NODE),
            (self.PYTEST_GREEN.replace("1 passed", "1 passed, 1 failed"), self.NODE),
            (f"{self.NODE} SKIPPED (no) [100%]\n=== 1 skipped in 0.01s ===\n", self.NODE),
            ("collected 1 item / 1 deselected\n=== 1 deselected in 0.01s ===\n", self.NODE),
            ("collected 0 items\n=== no tests ran in 0.01s ===\n", self.NODE),
        ]
        for output, test_id in refused:
            with self.subTest(output=output, test_id=test_id):
                with self.assertRaises(ValueError):
                    evolution.check_green(output, test_id)

    def test_replayed_promote_expectations_are_validated(self):
        check = ["python3", "check.py"]
        boundary = (
            {"op": "start", "item": "A", "check": check},
            {"op": "fail", "item": "A", "gate": "qa", "category": "contract", "evidence": "x"},
            {"op": "finish", "item": "A", "check": check, "evidence": "ok", "exit": 0},
        )
        ledger = evolution.Ledger()
        for event in boundary:
            ledger.apply(event)
        legacy = {"op": "promote", "category": "contract", "check": check, "bad": "bad",
                  "enforcer": "check.py", "expect": "missing contract", "expect_contains": None}
        test = {**legacy, "expect": None, "expect_mode": "test",
                "expect_test": "tests.test_x.T.test_a"}
        for bad in (
            {**legacy, "expect_mode": "regex"},
            {**legacy, "expect_mode": ["test"]},
            {**legacy, "expect_test": "tests.test_x.T.test_a"},
            {**legacy, "expect_test": None},
            {**legacy, "expect_mode": "test", "expect_test": "tests.test_x.T.test_a"},
            {**legacy, "expect_mode": "line", "expect_test": "tests.test_x.T.test_a"},
            {**legacy, "expect_mode": "contains", "expect_test": None},
            {**legacy, "expect_mode": "line", "expect": 3, "expect_test": None},
            {**test, "expect_test": None},
            {**test, "expect_test": ["tests.test_x.T.test_a"]},
            {**test, "expect_test": " "},
            {**test, "expect_test": "test_a"},
            {**test, "expect_contains": "x"},
        ):
            with self.subTest(bad=bad):
                before = json.dumps(ledger.status(), sort_keys=True)
                with self.assertRaises(ValueError):
                    ledger.apply(bad)
                self.assertEqual(json.dumps(ledger.status(), sort_keys=True), before)
        for good in (legacy, test, {**legacy, "expect_mode": "line", "expect_test": None},
                     {**legacy, "expect": None, "expect_contains": "x",
                      "expect_mode": "contains", "expect_test": None}):
            with self.subTest(good=good):
                ledger = evolution.Ledger()
                for event in (*boundary, good):
                    ledger.apply(event)
                self.assertEqual(ledger.status()["classes"]["contract"]["state"], "enforced")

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

    def test_milestone_completes_only_when_items_verified_and_gates_approved(self):
        self.cli("plan", "A", "B", "--gate", "design", "--needs", "B=A,design", "--base", "abc123")
        report = self.cli("next")
        self.assertEqual((report["planned"], report["runnable"], report["next"]), (2, ["A"], "A"))
        self.assertEqual(report["blocked"], {"B": ["A", "design"]})
        self.assertEqual(report["pending_approvals"], ["design"])
        self.start("A")
        self.cli("start", "B", "--", *CHECK, error="blocked by: A, design")
        self.assertEqual(self.cli("next")["in_progress"], [{"item": "A", "action": "build"}])
        self.finish("A")
        self.cli("start", "B", "--", *CHECK, error="blocked by: design")
        self.cli("approve", "design", "--decision", "owner signed off the design")
        self.cli("approve", "design", "--decision", "again", error="already approved")
        report = self.cli("next")
        self.assertEqual((report["runnable"], report["blocked"]), (["B"], {}))
        self.assertFalse(report["milestone_complete"])
        self.start("B")
        self.finish("B")
        report = self.cli("next")
        self.assertEqual((report["verified"], report["next"]), (2, None))
        self.assertTrue(report["milestone_complete"])
        plan = self.cli("status")["plan"]
        self.assertEqual(plan["base"], "abc123")
        self.assertEqual(plan["approved"], {"design": "owner signed off the design"})

    def test_unapproved_gate_keeps_milestone_open(self):
        self.cli("plan", "A", "--gate", "release")
        self.start("A")
        self.finish("A")
        report = self.cli("next")
        self.assertEqual(report["pending_approvals"], ["release"])
        self.assertFalse(report["milestone_complete"])
        self.cli("approve", "release", "--decision", "ship it")
        self.assertTrue(self.cli("next")["milestone_complete"])

    def test_approve_and_start_respect_the_frozen_plan(self):
        self.cli("approve", "design", "--decision", "ok", error="no plan")
        self.cli("plan", "A", "--gate", "design")
        before = self.log.read_bytes()
        self.cli("approve", "review", "--decision", "ok", error="not declared")
        self.cli("start", "Z", "--", *CHECK, error="not in the plan")
        self.cli("plan", "B", error="frozen")
        self.cli("plan", "B", "--decision", "x", error="frozen")
        self.cli("plan", "B", "--amend", error="--decision")
        self.cli("plan", "A", "--amend", "--decision", "x", error="duplicate name: A")
        self.cli("plan", "design", "--amend", "--decision", "x", error="duplicate name: design")
        self.assertEqual(self.log.read_bytes(), before)

    def test_amendments_only_add_and_cycles_are_refused(self):
        self.cli("plan", "A", "B", "--needs", "A=B", "--needs", "B=A", error="dependency cycle")
        self.cli("plan", "A", "--needs", "A=ghost", error="unknown dependency")
        self.cli("plan", "A", "--needs", "C=A", error="not a planned item")
        self.cli("plan", "A", "B", "--needs", "B=A")
        self.start("A")
        amend = ("--amend", "--decision", "scope grew")
        self.cli("plan", "C", "--needs", "A=C", *amend, error="started item")
        self.cli("plan", "C", "--needs", "B=C", "--needs", "C=B", *amend, error="dependency cycle")
        self.cli("plan", "C", "--gate", "qa-signoff", "--needs", "C=B,qa-signoff", *amend)
        plan = self.cli("status")["plan"]
        self.assertEqual(plan["items"], ["A", "B", "C"])
        self.assertEqual(plan["needs"], {"B": ["A"], "C": ["B", "qa-signoff"]})
        self.assertEqual(self.cli("next")["blocked"], {"B": ["A"], "C": ["B", "qa-signoff"]})

    def test_legacy_ledger_without_plan_is_unchanged_and_can_adopt_one(self):
        self.cli("next", error="no plan")
        self.start("A")
        self.start("free-form item")
        self.finish("A")
        status = self.cli("status")
        self.assertNotIn("plan", status)
        self.assertEqual((status["finished"], status["first_pass"]), (1, 1))
        self.cli("plan", "B", error="include started items")
        self.cli("plan", "A", "B", "--gate", "Bad", error="slug")
        self.cli("plan", "A", "free-form", "B", error="include started items")

    def test_unknown_operation_in_ledger_asks_for_an_upgrade(self):
        self.log.parent.mkdir()
        self.log.write_text('{"op": "teleport", "item": "A"}\n', encoding="utf-8")
        self.cli("status", error="written by a newer evolution.py; upgrade")

    def test_roles_separate_producer_from_detecting_gate(self):
        self.cli("start", "A", "--role", "backend", "--", *CHECK)
        self.cli("start", "B", "--role", "frontend", "--", *CHECK)
        self.cli("start", "A2", "--role", "Backend", "--", *CHECK, error="slug")
        self.finding("A", "default owner", gate="qa")
        self.cli("fail", "A", "--gate", "review", "--class", "schema", "--role", "frontend",
                 "--evidence", "frontend sent the wrong shape")
        self.finish("A")
        self.finish("B")
        status = self.cli("status")
        self.assertEqual(status["roles"]["backend"], {
            "failures": 1, "classes": {"contract": 1}, "caught_by": {"qa": 1},
            "owned": 1, "finished": 1, "first_pass": 0,
        })
        self.assertEqual(status["roles"]["frontend"], {
            "failures": 1, "classes": {"schema": 1}, "caught_by": {"review": 1},
            "owned": 1, "finished": 1, "first_pass": 1,
        })
        self.assertEqual(status["unattributed"], 0)
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([e.get("role") for e in events if e["op"] == "fail"], ["backend", "frontend"])

    def test_legacy_failures_without_roles_are_unattributed(self):
        self.start("A")
        self.finding("A", "no owner recorded")
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertTrue(all("role" not in e for e in events))
        status = self.cli("status")
        self.assertEqual((status["roles"], status["unattributed"]), ({}, 1))

    def test_lessons_beyond_the_brief_limit_are_reported_as_dropped(self):
        self.start("A")
        for i in range(6):
            self.finding("A", f"case {i}", f"check-{i}")
        self.finish("A")
        for i in range(6):
            self.cli("lesson", f"check-{i}", "--role", "qa", "--rule", f"Probe {i}")
        self.assertEqual(len(self.cli("brief", "qa")), 5)
        briefs = self.cli("status")["briefs"]
        self.assertEqual(briefs["qa"], {
            "active": [f"check-{i}" for i in reversed(range(1, 6))], "dropped": ["check-0"],
        })

    def write_ledger(self, *events):
        self.log.parent.mkdir(exist_ok=True)
        with self.log.open("a", encoding="utf-8") as stream:
            for event in events:
                stream.write(json.dumps(event) + "\n")

    def test_legacy_ledger_written_without_plan_can_adopt_one(self):
        check = list(CHECK)
        self.write_ledger(
            {"op": "start", "item": "A", "check": check},
            {"op": "finish", "item": "A", "evidence": "v0.0.5", "check": check, "exit": 0},
            {"op": "start", "item": "B", "check": check},
        )
        self.cli("plan", "A", "B", "C", "--needs", "B=A", "--needs", "C=B")
        report = self.cli("next")
        self.assertEqual((report["planned"], report["verified"]), (3, 1))
        self.assertEqual(report["in_progress"], [{"item": "B", "action": "build"}])
        self.assertEqual((report["blocked"], report["next"]), ({"C": ["B"]}, "B"))
        status = self.cli("status")
        self.assertEqual(status["plan"]["items"], ["A", "B", "C"])
        self.assertEqual(status["finished"], 1)

    def test_started_items_cannot_gain_unmet_dependencies(self):
        self.start("B")
        self.cli("plan", "A", "B", "--gate", "design", "--needs", "B=A,design",
                 error="started item B cannot depend on unmet A")
        self.cli("plan", "A", "B", "--gate", "design")
        self.cli("plan", "--needs", "B=design", "--amend", "--decision", "x",
                 error="started item B cannot depend on unmet design")
        self.start("A")
        self.finish("A")
        self.cli("approve", "design", "--decision", "approved")
        self.cli("plan", "--needs", "B=A,design", "--amend", "--decision", "record met order")
        self.assertEqual(self.cli("status")["plan"]["needs"], {"B": ["A", "design"]})

    def test_malformed_replayed_plan_and_approve_events_are_rejected(self):
        plan = {"op": "plan", "items": ["A"], "gates": ["release"], "needs": {},
                "base": None, "amend": False, "decision": None}
        bad_events = [
            {"op": "approve", "gate": "release", "decision": None},
            {"op": "approve", "gate": "release", "decision": "  "},
            {**plan, "op": "plan", "items": ["B"], "amend": True, "decision": 7},
            {**plan, "items": "B", "amend": True, "decision": "x"},
            {**plan, "items": [], "needs": {"A": "release"}, "amend": True, "decision": "x"},
        ]
        for bad in bad_events:
            with self.subTest(bad=bad):
                self.log.unlink(missing_ok=True)
                self.write_ledger(plan, bad)
                self.cli("next", error="line 2")
        self.log.unlink()
        self.write_ledger({**plan, "gates": [["release"]]})
        self.cli("status", error="malformed plan event")

    def test_amendment_must_add_something_and_keeps_approvals_and_base(self):
        self.cli("plan", "A", "B", "--gate", "design", "--needs", "B=A", "--base", "abc123")
        self.cli("approve", "design", "--decision", "signed off")
        before = self.log.read_bytes()
        self.cli("plan", "--needs", "B=A", "--amend", "--decision", "restate", error="must add new")
        self.cli("plan", "--amend", "--decision", "nothing", error="must add new")
        self.assertEqual(self.log.read_bytes(), before)
        self.cli("plan", "C", "--amend", "--decision", "more scope", "--base", "def456")
        plan = self.cli("status")["plan"]
        self.assertEqual(plan["base"], "abc123")
        self.assertEqual(plan["approved"], {"design": "signed off"})
        self.assertEqual(plan["items"], ["A", "B", "C"])

    def test_default_base_is_null_outside_git(self):
        self.cli("plan", "A")
        self.assertIsNone(self.cli("status")["plan"]["base"])
        self.assertIsNone(json.loads(self.log.read_text())["base"])

    def test_replayed_finish_without_evidence_leaves_item_unfinished(self):
        check = list(CHECK)
        self.write_ledger(
            {"op": "plan", "items": ["A"], "gates": [], "needs": {}, "base": None,
             "amend": False, "decision": None},
            {"op": "start", "item": "A", "check": check},
            {"op": "finish", "item": "A", "check": check, "exit": 0},
        )
        self.cli("next", error="line 3: malformed finish event: missing evidence")
        ledger = evolution.Ledger()
        for event in [json.loads(line) for line in self.log.read_text().splitlines()][:2]:
            ledger.apply(event)
        with self.assertRaises(ValueError):
            ledger.apply({"op": "finish", "item": "A", "check": check, "exit": 0})
        self.assertEqual(ledger.status()["items"]["A"]["action"], "build")
        self.assertFalse(ledger.next_report()["milestone_complete"])

    def test_start_with_list_role_is_rejected_at_apply(self):
        ledger = evolution.Ledger()
        with self.assertRaisesRegex(ValueError, "invalid role"):
            ledger.apply({"op": "start", "item": "A", "check": ["true"], "role": ["qa"]})
        self.assertEqual(ledger.items, {})

    def test_rejected_events_leave_status_unchanged(self):
        check = ["python3", "check.py"]
        ledger = evolution.Ledger()
        for event in (
            {"op": "plan", "items": ["A", "B"], "gates": ["design"], "needs": {},
             "base": None, "amend": False, "decision": None},
            {"op": "start", "item": "A", "check": check, "role": "builder"},
            {"op": "fail", "item": "A", "gate": "qa", "category": "contract", "evidence": "x"},
        ):
            ledger.apply(event)
        bad_events = [
            {"op": "finish", "item": "A", "check": check, "exit": 0},
            {"op": "finish", "item": "A", "check": check, "evidence": "ok", "exit": "0"},
            {"op": "finish", "item": "A", "check": check, "evidence": "ok", "exit": True},
            {"op": "fail", "item": "A", "gate": "qa", "category": ["contract"], "evidence": "x"},
            {"op": "fail", "item": "A", "gate": "QA", "category": "contract", "evidence": "x"},
            {"op": "fail", "item": "A", "gate": "qa", "category": "contract", "evidence": " "},
            {"op": "fail", "item": "A", "gate": "qa", "category": "c", "evidence": "x", "role": 3},
            {"op": "pause", "item": "A", "reason": None},
            {"op": "resume", "item": "A", "decision": ""},
            {"op": "start", "item": "B", "check": []},
            {"op": "start", "item": "B", "check": "python3 check.py"},
            {"op": "start", "item": "B", "check": [1, 2]},
            {"op": "start", "item": ["B"], "check": check},
            {"op": "lesson", "category": "contract", "role": "qa", "rule": 5},
            {"op": "approve", "gate": "design", "decision": None},
            {"op": "plan", "items": ["C"], "amend": True, "decision": "x", "needs": {"C": "A"}},
            {"op": "plan", "amend": True, "decision": "x"},
            ["op", "start"],
        ]
        for bad in bad_events:
            with self.subTest(bad=bad):
                before = json.dumps(ledger.status(), sort_keys=True)
                with self.assertRaises(ValueError):
                    ledger.apply(bad)
                self.assertEqual(json.dumps(ledger.status(), sort_keys=True), before)
