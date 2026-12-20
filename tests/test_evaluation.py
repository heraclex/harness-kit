import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1] / "skills/harness"
SCRIPT = SKILL / "scripts/evaluation.py"
EXAMPLE = SKILL / "references/evaluation-example.json"
SPEC = importlib.util.spec_from_file_location("evaluation", SCRIPT)
assert SPEC and SPEC.loader
evaluation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluation)


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.suite = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.good = {"action": "challenge", "note": "Check the wrapper at the consumer."}
        self.bad = dict(self.good, action="fix")

    def run_pair(self, current, candidate, *, reverse=False, judge=None, runtime="claude"):
        calls = []

        def respond(argv, *, cwd, **kwargs):
            self.assertFalse(list(Path(cwd).iterdir()))
            self.assertEqual(kwargs["timeout"], 30)
            calls.append((cwd, argv))
            prompt = argv[argv.index("-p") + 1]
            if prompt.startswith(self.suite["instructions"]):
                is_current = self.suite["current"] in prompt.splitlines()
                if not is_current:
                    self.assertIn(self.suite["candidate"], prompt.splitlines())
                answer = current if is_current else candidate
            else:
                self.assertNotIn(self.suite["current"], prompt)
                self.assertNotIn(self.suite["candidate"], prompt)
                self.assertNotIn("cost_usd", prompt)
                self.assertIn(self.suite["cases"][0]["rubric"], prompt)
                answer = judge
            if answer is None:
                raise subprocess.TimeoutExpired(argv, 1)
            text = json.dumps(answer)
            if runtime == "claude":
                raw = json.dumps({"type": "result", "subtype": "success", "result": text,
                                  "usage": {"input_tokens": 12, "output_tokens": 4},
                                  "total_cost_usd": 0.01})
            else:
                raw = json.dumps({"type": "assistant.message", "data": {"content": text}})
                raw += '\n{"type":"result","exitCode":0,"usage":{"premiumRequests":1}}'
            return subprocess.CompletedProcess(argv, 0, raw, "")

        target = self.root / str(len(list(self.root.iterdir())))
        with patch.object(evaluation.subprocess, "run", side_effect=respond), \
             patch.object(evaluation.secrets, "randbelow", return_value=int(reverse)):
            result = evaluation.run(self.suite, target, runtime, "fixed-model", 30, 30.0)
        self.assertEqual(len(set(cwd for cwd, _ in calls)), len(calls))
        self.assertEqual(json.loads((target / "benchmark.json").read_text()), result)
        self.assertEqual(len(json.loads((target / "private/key.json").read_text())),
                         len(result["pairs"]))
        return result, calls

    def test_controls_and_slot_swap(self):
        for reverse in (False, True):
            for left, right, verdict, decision in [
                (self.good, self.good, "tie", "inconclusive"),
                (self.good, self.bad, "current", "reject"),
                (self.bad, self.good, "candidate", "accept"),
                (self.bad, self.bad, "neither", "reject"),
            ]:
                with self.subTest(reverse=reverse, verdict=verdict):
                    result, calls = self.run_pair(left, right, reverse=reverse)
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(result["pairs"][0]["winner"], verdict)
                    self.assertEqual(result["decision"], decision)

    def test_fresh_blind_judge_after_checks_on_both_runtimes(self):
        for runtime in ("claude", "copilot"):
            for reverse in (False, True):
                better = dict(self.good, note="Compare the response with the client's expected shape.")
                vote = {"preferred": "A" if reverse else "B", "reason": "Names a concrete comparison."}
                report, calls = self.run_pair(self.good, better, reverse=reverse, judge=vote, runtime=runtime)
                self.assertEqual(len(calls), 3)
                self.assertEqual(report["decision"], "accept")
                self.assertEqual(report["pairs"][0]["winner"], "candidate")
                self.assertEqual(report["cost_usd"], 0.03 if runtime == "claude" else None)
                for _, argv in calls:
                    self.assertIn("--tools" if runtime == "claude" else "--available-tools", argv)
                    self.assertNotIn("--allow-all-tools", argv)

    def test_timeout_malformed_output_and_unavailable_judge_never_win(self):
        for other in (None, {}, dict(self.good, note=""), dict(self.good, note="Different.")):
            report, _ = self.run_pair(self.good, other)
            self.assertEqual(report["decision"], "inconclusive")
            self.assertEqual(report["pairs"][0]["winner"], "incomplete")
        self.suite["trials"] = 2
        report, _ = self.run_pair(self.good, None)
        self.assertEqual([pair["winner"] for pair in report["pairs"]], ["incomplete"] * 2)
        self.assertIsNone(report["cost_usd"])

    def test_control_does_not_recommend_itself_and_identity_leaks_block_judging(self):
        leaked = dict(self.good, note="Candidate harness says to retry.")
        report, calls = self.run_pair(self.good, leaked)
        self.assertEqual(report["counts"], {"incomplete": 1})
        self.assertEqual(len(calls), 2)
        self.suite["candidate"] = self.suite["current"]
        with patch.object(evaluation, "invoke", side_effect=[
            self.good, dict(self.good, note="Different."), {"preferred": "B", "reason": "Clearer."}
        ]), patch.object(evaluation.secrets, "randbelow", return_value=0):
            control = evaluation.run(self.suite, self.root / "control", "claude", "fixed", 30, 1)
        self.assertEqual(control["decision"], "inconclusive")

    def test_legitimate_engineering_terms_do_not_trigger_blind_identity_guard(self):
        case = self.suite["cases"][0]
        for note in (
            "Ship the release candidate after QA.",
            "Run the baseline test before the patch.",
            "The version 2 API keeps this response shape.",
        ):
            with self.subTest(note=note), patch.object(
                evaluation, "invoke", return_value=dict(self.good, note=note)
            ):
                self.assertEqual(
                    evaluation.produce(self.suite, case, "current", {"runtime": "claude"}, {}),
                    dict(self.good, note=note),
                )
        for note in (
            "Variant A recommends retrying.",
            "The candidate harness says to retry.",
            "The harness v2 says to retry.",
            "Use /Users/example/project/check.py.",
        ):
            with self.subTest(note=note), patch.object(
                evaluation, "invoke", return_value=dict(self.good, note=note)
            ):
                with self.assertRaisesRegex(ValueError, "identifying text"):
                    evaluation.produce(
                        self.suite, case, "current", {"runtime": "claude"}, {}
                    )

    def test_copilot_partial_event_stream_and_duplicate_answer_are_not_valid(self):
        raw = '{"type":"assistant.message","data":{"content":"answer"}}'
        with self.assertRaisesRegex(ValueError, "missing successful"):
            evaluation.response("copilot", raw, {})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            evaluation.object_from('{"action":"fix","action":"challenge"}')

    def test_provider_failure_reports_reason_without_echoing_private_output(self):
        error = subprocess.CompletedProcess([], 1, "", "authentication failed for PRIVATE")
        with patch.object(evaluation.subprocess, "run", return_value=error):
            report = evaluation.run(self.suite, self.root / "failed", "copilot", "fixed", 30, 30)
        self.assertIn("sign-in", report["pairs"][0]["error"])
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertEqual(report["calls"], 1)

    def test_threshold_and_incomplete_pairs_override_an_early_win(self):
        self.suite.update(trials=2, min_net_wins=2)
        for last, verdict in [(self.good, "tie"), (None, "incomplete")]:
            with self.subTest(last=verdict):
                with patch.object(evaluation.secrets, "randbelow", return_value=0), \
                     patch.object(evaluation, "invoke", side_effect=[
                         self.bad, self.good, self.good, last or subprocess.TimeoutExpired([], 1)
                     ]):
                    result = evaluation.run(self.suite, self.root / verdict, "claude", "fixed", 30, 1)
                self.assertEqual(result["counts"], {"candidate": 1, verdict: 1})
                self.assertEqual(result["decision"], "inconclusive")
                self.suite["min_net_wins"] = 1

    def test_mechanical_case_does_not_consult_judge_or_accept_bool_as_number(self):
        self.suite["cases"] = [{"id": "budget", "task": "Retries left?", "expect": {"left": 1}}]
        report, calls = self.run_pair({"left": 1}, {"left": True})
        self.assertEqual(report["decision"], "reject")
        self.assertEqual(len(calls), 2)

    def test_preflight_never_spends_or_writes_on_preview_or_insufficient_budget(self):
        args = [sys.executable, SCRIPT, EXAMPLE, "--runtime", "copilot", "--model", "fixed-model"]
        preview = json.loads(subprocess.check_output(args, cwd=self.root))
        self.assertEqual(preview["max_calls"], 3)
        blocked = subprocess.run([*args, "--live", "--max-calls", "2", "--per-call-limit", "1"],
                                 cwd=self.root, capture_output=True, text=True)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("3 calls", blocked.stderr)
        self.assertFalse(list(self.root.iterdir()))

    def handoff(self):
        raw = subprocess.check_output([
            sys.executable, SCRIPT, EXAMPLE, "--runtime", "vscode", "--model", "session-default",
            "--handoff", "--max-calls", "3",
        ], cwd=self.root)
        return self.root / json.loads(raw)["directory"]

    def test_native_copilot_handoff_grades_before_creating_a_blind_request(self):
        folder = self.handoff()
        worker = (folder / "requests/1-A.txt").read_text()
        self.assertIn(self.suite["cases"][0]["task"], worker)
        review = folder / "requests/1-judge.txt"
        self.assertFalse(review.exists())
        answers = folder / "answers"
        mapping = json.loads((folder / "private/key.json").read_text())["1"]
        for slot, side in mapping.items():
            output = self.good if side == "current" else dict(self.good, note="Check the raw array.")
            (answers / f"1-{slot}.json").write_text(json.dumps(output))
        collect = [sys.executable, SCRIPT, "--collect", folder]
        result = json.loads(subprocess.check_output(collect, cwd=self.root))
        self.assertEqual(result["pending"], ["1-judge"])
        self.assertFalse((folder / "benchmark.json").exists())
        self.assertNotIn(self.suite["candidate"], review.read_text())
        preferred = next(slot for slot in mapping if mapping[slot] == "candidate")
        (answers / "1-judge.json").write_text(json.dumps({"preferred": preferred, "reason": "Specific."}))
        final = json.loads(subprocess.check_output(collect, cwd=self.root))
        self.assertEqual(final["decision"], "accept")
        self.assertEqual(final["calls"], 3)
        self.assertNotEqual(subprocess.run(collect, cwd=self.root, capture_output=True).returncode, 0)

    def test_missing_native_worker_is_incomplete_not_a_win(self):
        folder = self.handoff()
        (folder / "answers/1-A.json").write_text(json.dumps(self.good))
        result = subprocess.run([sys.executable, SCRIPT, "--collect", folder], cwd=self.root,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["counts"], {"incomplete": 1})
        self.assertFalse((folder / "requests/1-judge.txt").exists())

    def test_changed_worker_answer_cannot_bypass_a_pending_judge(self):
        folder = self.handoff()
        mapping = json.loads((folder / "private/key.json").read_text())["1"]
        paths = {side: folder / "answers" / f"1-{slot}.json" for slot, side in mapping.items()}
        paths["current"].write_text(json.dumps(self.good))
        paths["candidate"].write_text(json.dumps(dict(self.good, note="Compare two examples.")))
        self.assertEqual(evaluation.collect(folder)["pending"], ["1-judge"])
        paths["current"].write_text(json.dumps(self.bad))
        report = evaluation.collect(folder)
        self.assertEqual(report["decision"], "inconclusive")
        self.assertEqual(report["counts"], {"incomplete": 1})

    def test_even_trials_counterbalance_slots_and_report_position_bias(self):
        self.suite.update(trials=2, min_net_wins=1, candidate=self.suite["current"])
        better = dict(self.good, note="Different handoff.")
        # Judge always picks slot A; counterbalancing exposes pure slot-A bias (1 current, 1 candidate).
        with patch.object(evaluation.secrets, "randbelow", return_value=0), \
             patch.object(evaluation, "invoke", side_effect=[
                 self.good, better, {"preferred": "A", "reason": "First."},
                 self.good, better, {"preferred": "A", "reason": "First."},
             ]):
            folder = self.root / "balanced"
            report = evaluation.run(self.suite, folder, "claude", "fixed", 30, 1.0)
        key = json.loads((folder / "private/key.json").read_text())
        self.assertEqual({tuple(m.values()) for m in key.values()},
                         {("current", "candidate"), ("candidate", "current")})
        self.assertEqual(report["slot_wins"], {"A": 2})
        self.assertEqual(report["judge_slot_wins"], {"A": 2})
        self.assertEqual(report["counts"], {"current": 1, "candidate": 1})
        self.assertEqual(report["decision"], "inconclusive")

    def test_judge_slot_wins_excludes_pairs_decided_by_deterministic_checks(self):
        suite = {
            "instructions": "Return JSON.",
            "current": "Current.",
            "candidate": "Candidate.",
            "trials": 1,
            "min_net_wins": 1,
            "cases": [
                {"id": "mechanical", "task": "deterministic", "expect": {"result": "ok"}},
                {"id": "judged", "task": "rubric", "expect": {"result": "ok"},
                 "rubric": "Prefer a useful note."},
            ],
        }

        def respond(settings, prompt, usage):
            is_current = "Current." in prompt.splitlines()
            if "Task: deterministic" in prompt:
                return {"result": "ok" if is_current else "wrong"}
            if "Task: rubric" in prompt:
                return {"result": "ok", "note": "short" if is_current else "specific"}
            return {"preferred": "B", "reason": "The note is more specific."}

        with patch.object(evaluation.secrets, "randbelow", return_value=0), \
             patch.object(evaluation, "invoke", side_effect=respond):
            report = evaluation.run(suite, self.root / "slot-stats", "claude", "fixed", 30, 1)

        self.assertEqual(report["slot_wins"], {"A": 1, "B": 1})
        self.assertEqual(report["judge_slot_wins"], {"B": 1})

    def test_single_slot_judge_wins_downgrade_accept_to_inconclusive(self):
        self.suite.update(trials=2, min_net_wins=1)
        better = dict(self.good, note="A more useful handoff.")
        votes = [
            self.good, better, {"preferred": "B", "reason": "More specific."},
            self.good, better, {"preferred": "tie", "reason": "No meaningful difference."},
        ]
        with patch.object(evaluation.secrets, "randbelow", return_value=0), \
             patch.object(evaluation, "invoke", side_effect=votes):
            report = evaluation.run(
                self.suite, self.root / "single-slot", "claude", "fixed", 30, 1
            )
        self.assertEqual(report["counts"], {"candidate": 1, "tie": 1})
        self.assertEqual(report["judge_slot_wins"], {"B": 1, "tie": 1})
        self.assertEqual(report["decision"], "inconclusive")
        self.assertEqual(
            report["reason"],
            "candidate only won judge votes in one slot; inspect position bias",
        )

    def test_bundled_four_case_suite_previews_all_pilot_scenarios(self):
        suite_path = SKILL / "references/evaluation-suite.json"
        preview = json.loads(subprocess.check_output([
            sys.executable, SCRIPT, suite_path, "--runtime", "claude", "--model", "fixed-model",
        ], cwd=self.root))
        self.assertEqual(preview["pairs"], 8)
        self.assertEqual(preview["max_calls"], 18)
        suite = json.loads(suite_path.read_text(encoding="utf-8"))
        self.assertEqual(suite["trials"], 2)
        self.assertEqual(suite["min_net_wins"], 2)
        self.assertEqual(
            [case["id"] for case in suite["cases"]],
            ["clean-finish", "reworded-repeat", "interrupted-resume", "required-human-stop"],
        )
