import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "skills/harness/scripts/evolution.py"
CHECK = (sys.executable, "check.py")
_spec = importlib.util.spec_from_file_location("evolution", SCRIPT)
evolution = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(evolution)

# One enforcer for both trees; marker files in a tree select the behavior under test.
UNITTEST_ENFORCER = '''\
import atexit
import functools
import os
import sys
import threading
import traceback
import unittest
from pathlib import Path

from tests.helpers import in_thread


def state():
    return Path("result").read_text()


def flag(name):
    return Path(name).exists()


if flag("exit-late"):
    atexit.register(os._exit, 3)
if flag("lenient"):
    unittest.TestCase.assertEqual = lambda self, first, second, msg=None: None


def no_wraps(test):
    def run(self):
        self.assertEqual(state(), "ok", "missing contract")
    return run


class T(unittest.TestCase):
    def setUp(self):
        self.assertFalse(flag("setup-fails"), "missing contract")

    def tearDown(self):
        self.assertFalse(flag("teardown-fails"), "missing contract")

    def test_contract(self):
        print("Traceback (most recent call last):")
        print('{"tests_run": 1, "events": [{"outcome": "failure"}]}')
        if flag("crash"):
            raise RuntimeError("missing contract")
        if flag("skip"):
            self.skipTest("missing contract")
        if flag("exit"):
            sys.exit("missing contract")
        if flag("hard-exit"):
            os._exit(1)
        if flag("unrelated"):
            self.fail("unrelated drift")
        if flag("quoted"):
            try:
                {}["missing contract"]
            except KeyError:
                self.fail(traceback.format_exc())
        if flag("duplicate"):
            self._outcome.result.addSuccess(self)
        if flag("late-check"):
            self.addCleanup(self.assertEqual, state(), "ok", "missing contract")
            return
        if flag("argv"):
            self.assertNotIn("unittest", sys.argv[0], "missing contract")
        if flag("thread-crash"):
            worker = threading.Thread(target=Path("absent").read_text)
            worker.start()
            worker.join()
        if flag("thread-escape"):
            worker = threading.Thread(target=self.assertEqual,
                                      args=(state(), "ok", "missing contract"))
            worker.start()
            worker.join()
            return
        self.assertEqual(state(), "ok", "missing contract")

    def test_joined_thread(self):
        errors = []

        def check():
            try:
                self.assertEqual(state(), "ok", "missing contract")
            except AssertionError as exc:
                errors.append(exc)

        worker = threading.Thread(target=check)
        worker.start()
        worker.join()
        if errors:
            raise errors[0]

    @in_thread
    def test_threaded(self):
        self.assertEqual(state(), "ok", "missing contract")

    @no_wraps
    def test_unwrapped(self):
        pass

    @unittest.expectedFailure
    def test_expected(self):
        self.assertEqual(state(), "ok", "missing contract")

    def test_always(self):
        self.fail("missing contract")


class Lax(unittest.TestCase):
    failureException = Exception

    def test_contract(self):
        if state() != "ok":
            raise RuntimeError("missing contract")


class Base(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(state(), "ok", "missing contract")


class Inherited(Base):
    pass


class Redefined(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(state(), "ok", "missing contract")

    def test_contract(self):  # noqa: F811
        pass


class Twice(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(state(), "ok", "missing contract")


class Twice(unittest.TestCase):  # noqa: F811
    def test_contract(self):
        pass


class Reassigned(unittest.TestCase):
    def test_contract(self):
        pass


def replacement(self):
    self.assertEqual(state(), "ok", "missing contract")


Reassigned.test_contract = replacement


class Swapped(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(state(), "ok", "missing contract")


def swap():
    global Swapped
    Swapped = type("Swapped", (unittest.TestCase,), {"test_contract": Swapped.test_contract})


swap()


class Runs(unittest.TestCase):
    def run(self, result=None):
        return super().run(result)

    def test_contract(self):
        self.assertEqual(state(), "ok", "missing contract")


class TestPlain:
    def test_contract(self):
        assert state() == "ok", "missing contract"


def test_plain():
    assert state() == "ok", "missing contract"
'''
# Appended to the enforcer: class keywords and wraps-preserving replacements after the class body.
UNITTEST_EXTRA = '''

from unittest import mock


class Plugin:
    def __init_subclass__(cls, name=None, func=None, **kwargs):
        super().__init_subclass__(**kwargs)


class Registered(Plugin, unittest.TestCase, name="json", func="load"):
    def test_contract(self):
        self.assertEqual(state(), "ok", "missing contract")


@mock.patch.dict(os.environ, {"CONTRACT": "on"})
class PatchedEnv(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(os.environ["CONTRACT"], "on")
        self.assertEqual(state(), "ok", "missing contract")


@mock.patch("os.getcwd", return_value="/")
class PatchedCwd(unittest.TestCase):
    def test_contract(self, getcwd):
        self.assertEqual(os.getcwd(), "/")
        self.assertEqual(state(), "ok", "missing contract")


class Wrapped(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(state(), "ok", "missing contract")


Wrapped.test_contract = functools.wraps(Wrapped.test_contract)(
    lambda self: Wrapped.test_contract.__wrapped__(self))
'''
UNITTEST_HELPERS = '''\
import functools
import threading


def in_thread(test):
    @functools.wraps(test)
    def run(self):
        errors = []

        def target():
            try:
                test(self)
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=target)
        worker.start()
        worker.join()
        if errors:
            raise errors[0]
    return run
'''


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

    def finding(self, item, evidence, category="contract", gate="review", attempt=None, error=None):
        args = ["fail", item, "--gate", gate, "--class", category, "--evidence", evidence]
        if attempt is not None:
            args.extend(["--attempt", attempt])
        return self.cli(*args, error=error)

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

    def test_explicit_attempt_uses_strongest_route_independent_of_order(self):
        for findings in (
            (("runner-output-trust", "council"), ("test-identity", "challenge")),
            (("test-identity", "challenge"), ("runner-output-trust", "council")),
        ):
            with self.subTest(findings=findings):
                self.log.unlink(missing_ok=True)
                self.start("A")
                for index in range(2):
                    self.finding("A", f"prior-runner-{index}.md",
                                 category="runner-output-trust", attempt=f"runner-r{index}")
                self.finding("A", "prior-identity.md", category="test-identity", attempt="identity-r0")
                for category, _ in findings:
                    self.finding("A", f"review-{category}.md", category=category, attempt="review-r2")
                self.assertEqual(self.cli("status")["items"]["A"]["action"], "council")
                attempts = self.cli("status")["items"]["A"]["attempts"]
                self.assertEqual(attempts, {"runner-output-trust": 3, "test-identity": 2})

    def test_legacy_same_evidence_groups_routes_and_new_attempt_replaces_route(self):
        for findings in (
            (("runner-output-trust", "council"), ("test-identity", "challenge")),
            (("test-identity", "challenge"), ("runner-output-trust", "council")),
        ):
            with self.subTest(findings=findings):
                self.log.unlink(missing_ok=True)
                self.start("A")
                self.finding("A", "prior-runner-1.md", category="runner-output-trust")
                self.finding("A", "prior-runner-2.md", category="runner-output-trust")
                self.finding("A", "prior-identity.md", category="test-identity")
                for category, _ in findings:
                    self.finding("A", "review-r2.md", category=category)
                self.assertEqual(self.cli("status")["items"]["A"]["action"], "council")
                self.finding("A", "review-r3.md", category="format")
                self.assertEqual(self.cli("status")["items"]["A"]["action"], "fix")

    def test_attempt_id_is_validated_and_duplicate_class_is_rejected(self):
        self.start("A")
        self.finding("A", "review.md", attempt="review-r2")
        self.finding("A", "review.md", attempt="review-r2", error="already recorded")
        self.finding("A", "review.md", attempt="Bad ID", error="attempt")
        self.assertEqual(self.cli("status")["items"]["A"]["failures"], 1)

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

    def unittest_fixture(self, extra=""):
        self.start("A")
        self.finding("A", "first report")
        self.finish("A")
        bad = self.root / "bad"
        for folder in (self.root, bad):
            (folder / "tests").mkdir(parents=True)
            (folder / "tests/__init__.py").write_text("", encoding="utf-8")
            (folder / "tests/helpers.py").write_text(UNITTEST_HELPERS, encoding="utf-8")
            (folder / "tests/test_x.py").write_text(UNITTEST_ENFORCER + extra, encoding="utf-8")
        (bad / "result").write_text("broken", encoding="utf-8")
        return bad

    def promote_unittest(self, test="T.test_contract", command=None, **kwargs):
        command = command or [sys.executable, "-m", "unittest", f"tests.test_x.{test}"]
        return self.cli(
            "promote", "contract", "--bad", "bad", "--enforcer", "tests/test_x.py", "--unittest",
            "--expect-contains", "missing contract", "--", *command, **kwargs,
        )

    def test_promote_unittest_proves_a_regression_test_from_bad_and_fixed_replay(self):
        self.unittest_fixture()
        self.cli("lesson", "contract", "--role", "builder", "--rule", "Check both ends.")
        # Printed tracebacks and report-like lines are ignored; only the runner's report counts.
        result = self.promote_unittest()
        self.assertEqual(result["state"], "enforced")
        self.assertEqual(result["enforcer"],
                         [sys.executable, "-m", "unittest", "tests.test_x.T.test_contract"])
        event = json.loads(self.log.read_text().splitlines()[-1])
        self.assertIs(event["unittest"], True)
        self.assertEqual(self.cli("brief", "builder"), [])
        self.assertEqual(self.cli("status")["classes"]["contract"]["state"], "enforced")

    def test_promote_unittest_accepts_class_statements_with_name_and_func_keywords(self):
        self.unittest_fixture(UNITTEST_EXTRA)
        self.assertEqual(self.promote_unittest("Registered.test_contract")["state"], "enforced")

    def test_promote_unittest_accepts_wraps_preserving_replacements_after_the_class_body(self):
        self.unittest_fixture(UNITTEST_EXTRA)
        for test in ("PatchedEnv.test_contract", "PatchedCwd.test_contract",
                     "Wrapped.test_contract"):
            with self.subTest(test=test):
                self.assertEqual(self.promote_unittest(test)["state"], "enforced")

    def test_promote_unittest_accepts_bodies_that_run_in_a_joined_thread(self):
        self.unittest_fixture()
        for test in ("T.test_threaded", "T.test_joined_thread"):
            with self.subTest(test=test):
                self.assertEqual(self.promote_unittest(test)["state"], "enforced")

    def test_promote_unittest_refuses_anything_but_one_body_assertion_then_one_success(self):
        bad = self.unittest_fixture()
        before = self.log.read_bytes()
        failure = "did not reproduce expected failure: "
        one = "expected exactly one failure of the named test, got "
        for name, test, error in (
            ("crash", "T.test_contract", one + "['error']"),
            ("exit", "T.test_contract", one + "['error']"),
            ("hard-exit", "T.test_contract", "the runner wrote 0 reports, exit 1"),
            ("skip", "T.test_contract", one + "['skip']"),
            ("setup-fails", "T.test_contract", "the test body never ran"),
            ("late-check", "T.test_contract", "the AssertionError was not raised through the "
                                              "test body"),
            ("", "Lax.test_contract", "the failure raised builtins.RuntimeError, not an "
                                      "AssertionError"),
            ("teardown-fails", "T.test_contract", one + "['failure', 'failure']"),
            ("unrelated", "T.test_contract",
             "the assertion message does not match the expected diagnostic: 'unrelated drift'"),
            ("quoted", "T.test_contract", "the assertion message is unreadable or quotes a traceback"),
            ("thread-escape", "T.test_contract",
             "an exception escaped a thread (builtins.AssertionError)"),
            ("exit-late", "T.test_contract", "the runner exited 3 after its report"),
            ("", "T.test_expected", one + "['expected_failure']"),
        ):
            with self.subTest(bad=name or test):
                if name:
                    (bad / name).write_text("", encoding="utf-8")
                try:
                    self.promote_unittest(test, error=failure + error)
                finally:
                    if name:
                        (bad / name).unlink()
        fixed = "fixed check did not pass: "
        one = "expected exactly one success of the named test, got "
        for name, test, error in (
            ("", "T.test_always", one + "['failure']"),
            ("skip", "T.test_contract", one + "['skip']"),
            ("duplicate", "T.test_contract", one + "['success', 'success']"),
            ("thread-crash", "T.test_contract",
             "an exception escaped a thread (builtins.FileNotFoundError)"),
            ("argv", "T.test_contract", "the recorded command exited 1, expected 0"),
            ("lenient", "T.test_contract", "unittest was modified during the run: "
                                           "unittest.case.TestCase.assertEqual"),
        ):
            with self.subTest(fixed=name or test):
                if name:
                    (self.root / name).write_text("", encoding="utf-8")
                if name == "lenient":
                    (self.root / "result").write_text("broken", encoding="utf-8")
                try:
                    self.promote_unittest(test, error=fixed + error)
                finally:
                    if name:
                        (self.root / name).unlink()
                    (self.root / "result").write_text("ok", encoding="utf-8")
        self.assertEqual(self.log.read_bytes(), before)

    def test_promote_unittest_refuses_tests_not_tied_to_one_enforcer_def(self):
        self.unittest_fixture()
        before = self.log.read_bytes()
        for test, error in (
            ("Inherited.test_contract", "must be bound once in the class body"),
            ("Redefined.test_contract", "must be bound once in the class body"),
            ("Twice.test_contract", "Twice must be bound once in tests/test_x.py"),
            ("Reassigned.test_contract", "Reassigned.test_contract was replaced after the class "
                                         "body ran without a functools.wraps __wrapped__ chain"),
            ("Swapped.test_contract", "Swapped is not the class its class statement created"),
            ("T.test_unwrapped", "cannot establish the original"),
            ("Runs.test_contract", "overrides unittest's run machinery: Runs.run"),
            ("TestPlain.test_contract", "is not a unittest.TestCase subclass"),
            ("test_plain", "plain test function"),
            ("T.setUp", "must name one test method"),
        ):
            with self.subTest(test=test):
                self.promote_unittest(test, error=error)
        for command, error in (
            ([sys.executable, "-m", "pytest", "tests/test_x.py::test_plain"], "must be exactly"),
            ([sys.executable, "-m", "unittest", "-v", "tests.test_x.T.test_contract"],
             "must be exactly"),
            ([sys.executable, "-m", "unittest", "tests.helpers.T.test_contract"],
             "not in the declared --enforcer"),
        ):
            with self.subTest(command=command):
                self.promote_unittest(command=command, error=error)
        # Without --unittest, the runner's own traceback keeps the plain crash guard closed.
        self.cli(
            "promote", "contract", "--bad", "bad", "--enforcer", "tests/test_x.py",
            "--expect-contains", "missing contract", "--",
            sys.executable, "-m", "unittest", "tests/test_x.py", "-k", "T.test_contract",
            error="did not reproduce expected failure",
        )
        self.assertEqual(self.log.read_bytes(), before)

    def test_replayed_unittest_promote_is_validated(self):
        boundary = (
            {"op": "start", "item": "A", "check": list(CHECK)},
            {"op": "fail", "item": "A", "gate": "qa", "category": "contract", "evidence": "x"},
            {"op": "finish", "item": "A", "check": list(CHECK), "evidence": "ok", "exit": 0},
        )
        promote = {"op": "promote", "category": "contract", "bad": "bad",
                   "enforcer": "tests/test_x.py", "expect": None,
                   "expect_contains": "missing contract", "unittest": True,
                   "check": ["python3", "-m", "unittest", "tests.test_x.T.test_contract"]}
        for bad in ({**promote, "unittest": "yes"}, {**promote, "check": list(CHECK)}):
            with self.subTest(bad=bad):
                ledger = evolution.Ledger()
                for event in boundary:
                    ledger.apply(event)
                with self.assertRaises(ValueError):
                    ledger.apply(bad)
                self.assertEqual(ledger.status()["classes"]["contract"]["state"], "observed")
        ledger.apply(promote)
        self.assertEqual(ledger.status()["classes"]["contract"]["state"], "enforced")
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

    @unittest.skipUnless(os.name == "posix", "session ownership requires file locking")
    def test_session_handoff_fences_stale_writers_across_processes(self):
        self.cli("plan", "A")
        self.cli("--session", "first", "session-start", "--budget-seconds", "300")
        self.cli("--session", "first", "start", "A", "--", *CHECK)
        self.cli("--session", "first", "fail", "A", "--gate", "qa", "--class", "lost",
                 "--evidence", "repro")
        before = self.log.read_bytes()
        self.cli("--session", "second", "session-start", error="already active")
        self.cli("--session", "second", "session-stop", "--note", "take over", error="active session")
        self.finish("A", error="active session")
        self.assertEqual(self.log.read_bytes(), before)
        self.cli("--session", "first", "session-stop", "--note", "tree clean; retry A")
        self.assertIsNone(self.cli("next")["next"])
        self.cli("--session", "second", "session-start", "--budget-seconds", "600", error="frozen")
        self.cli("--session", "first", "session-start", error="already used")
        self.cli("--session", "second", "session-start")
        self.cli("--session", "first", "pause", "A", "--reason", "stale", error="active session")
        state = self.cli("status")
        self.assertEqual(state["session"]["handoff"], "tree clean; retry A")
        self.assertEqual(state["items"]["A"]["attempts"], {"lost": 1})
        self.cli("--session", "second", "finish", "A", "--evidence", "checked", "--", *CHECK)
        self.cli("--session", "second", "session-stop", "--note", "ready for review")
        self.assertTrue(self.cli("next")["milestone_complete"])

    def test_clock_charges_only_open_intervals_and_refuses_budget_reset(self):
        ledger = evolution.Ledger()
        ledger.apply({"op": "plan", "items": ["A"]})
        with self.assertRaisesRegex(ValueError, "positive"):
            ledger.apply({"op": "session-start", "session": "one", "at_ms": 0, "budget_seconds": 0})
        ledger.apply({"op": "session-start", "session": "one", "at_ms": 1000, "budget_seconds": 5})
        ledger.apply({"op": "session-stop", "session": "one", "at_ms": 2500, "note": "wait"})
        ledger.apply({"op": "session-start", "session": "two", "at_ms": 50000})
        work = {"op": "start", "item": "A", "check": list(CHECK), "session": "two"}
        with self.assertRaisesRegex(ValueError, "backwards"):
            ledger.apply({**work, "at_ms": 49999})
        with self.assertRaisesRegex(ValueError, "exhausted"):
            ledger.apply({**work, "at_ms": 53500})
        ledger.apply({"op": "session-stop", "session": "two", "at_ms": 53600, "note": "stop"})
        state = ledger.status()["session"]
        self.assertEqual((state["active_seconds"], state["remaining_seconds"]), (5.1, 0))
        with self.assertRaisesRegex(ValueError, "exhausted"):
            ledger.apply({"op": "session-start", "session": "three", "at_ms": 60000})

    @unittest.skipUnless(os.name == "posix", "session ownership requires file locking")
    def test_only_an_owner_budget_decision_reopens_an_exhausted_clock(self):
        self.cli("plan", "A")
        raise_budget = ("budget", "--budget-seconds", "600", "--decision", "owner raised it")
        self.cli(*raise_budget, error="first session-start")
        self.cli("--session", "first", "session-start", "--budget-seconds", "1")
        time.sleep(1.1)
        self.cli("--session", "first", "session-stop", "--note", "out of time")
        self.cli("--session", "second", "session-start", error="exhausted")
        self.cli("--session", "first", *raise_budget, error="omit --session")
        self.cli("budget", "--budget-seconds", "600", error="--decision")
        self.assertEqual(self.cli(*raise_budget)["budget_seconds"], 600)
        self.cli("--session", "second", "session-start")
        self.assertEqual(self.cli("status")["session"]["budget_seconds"], 600)

    def test_expired_or_late_check_cannot_finish(self):
        ledger = evolution.Ledger()
        ledger.apply({"op": "plan", "items": ["A"]})
        ledger.apply({"op": "session-start", "session": "lead", "at_ms": 1000, "budget_seconds": 1})
        ledger.apply({"op": "start", "session": "lead", "item": "A", "check": list(CHECK), "at_ms": 1001})
        finish = {"op": "finish", "session": "lead", "item": "A", "check": list(CHECK), "evidence": "QA"}
        with patch.object(evolution, "LOG", self.log), patch.object(evolution, "run_check") as check:
            check.return_value.returncode = 0
            with patch.object(evolution, "now_ms", return_value=2000):
                self.assertIsNone(ledger.next_report()["next"])
                with self.assertRaisesRegex(ValueError, "exhausted"):
                    evolution.execute(ledger, finish.copy())
                check.assert_not_called()
            with patch.object(evolution, "now_ms", side_effect=[1999, 2000]):
                with self.assertRaisesRegex(ValueError, "exhausted"):
                    evolution.execute(ledger, finish.copy())
                check.assert_called_once()
        self.assertFalse(self.log.exists())
        self.assertEqual(ledger.items["A"].action, "build")

    def test_drop_preserves_decisions_dependencies_and_requires_nonempty_completion(self):
        self.cli("plan", "A", "B", "C", "--gate", "owner", "--needs", "B=A")
        self.start("A")
        self.finding("A", "escalated report", category="contract")
        self.finding("A", "escalated report 2", category="contract")
        self.finding("A", "escalated report 3", category="contract")
        self.finding("A", "escalated report 4", category="contract")
        self.cli("drop", "A", "--decision", "Owner descoped and reverted A",
                 error="dependents must be dropped first")
        self.cli("drop", "missing", "--decision", "out of scope", error="not in the plan")
        self.cli("drop", "B", "--decision", "Owner descoped dependent B")
        dropped = self.cli("drop", "A", "--decision", "Owner descoped and reverted A")
        self.assertEqual(dropped, {"A": "Owner descoped and reverted A", "B": "Owner descoped dependent B"})
        self.cli("drop", "C", "--decision", "Remove the final active item",
                 error="cannot drop the last active item")
        report = self.cli("next")
        self.assertEqual((report["planned"], report["total_planned"], report["verified"]), (1, 3, 0))
        self.assertEqual(report["dropped"], {
            "A": "Owner descoped and reverted A", "B": "Owner descoped dependent B"})
        self.assertEqual(report["runnable"], ["C"])
        self.assertFalse(report["milestone_complete"])
        self.start("C")
        self.finish("C")
        self.assertFalse(self.cli("next")["milestone_complete"])
        self.cli("approve", "owner", "--decision", "Owner approved the remaining scope")
        report = self.cli("next")
        self.assertTrue(report["milestone_complete"])
        self.assertEqual((report["verified"], report["planned"]), (1, 1))

    def test_drop_refuses_verified_items_and_replayed_drop_is_validated(self):
        self.cli("plan", "A", "B")
        self.start("A")
        self.finish("A")
        self.cli("drop", "A", "--decision", "too late", error="already verified")
        self.cli("drop", "B", "--decision", "owner descoped B")
        self.cli("drop", "B", "--decision", "duplicate decision", error="already dropped")
        bad = evolution.Ledger()
        bad.apply({"op": "plan", "items": ["A"], "gates": [], "needs": {},
                   "base": None, "amend": False, "decision": None})
        with self.assertRaisesRegex(ValueError, "malformed drop event"):
            bad.apply({"op": "drop", "item": "A", "decision": " "})
        self.assertEqual(bad.status()["plan"]["dropped"], {})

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
        self.finding("A", "default owner", gate="qa", attempt="qa-1")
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
        self.assertEqual(status["findings"], [
            {"item": "A", "role": "backend", "gate": "qa", "class": "contract",
             "attempt": "qa-1", "evidence": "default owner", "route": "fix"},
            {"item": "A", "role": "frontend", "gate": "review", "class": "schema",
             "attempt": None, "evidence": "frontend sent the wrong shape", "route": "fix"},
        ])
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([e.get("role") for e in events if e["op"] == "fail"], ["backend", "frontend"])

    def test_legacy_failures_without_roles_are_unattributed(self):
        self.start("A")
        self.finding("A", "no owner recorded")
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertTrue(all("role" not in e for e in events))
        status = self.cli("status")
        self.assertEqual((status["roles"], status["unattributed"]), ({}, 1))
        self.assertIsNone(status["findings"][0]["role"])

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
