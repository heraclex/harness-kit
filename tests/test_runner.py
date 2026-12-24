import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/harness/scripts"
RUNNER = SCRIPTS / "runner.py"
EVOLUTION = SCRIPTS / "evolution.py"
AUDIT = SCRIPTS / "audit.py"
FAKE_WORKER = """\
import json, os, subprocess, sys, time
from pathlib import Path
item, role, report = sys.argv[1:4]
control = Path(os.environ["FAKE_CONTROL"])
with (control / "calls.log").open("a") as stream:
    stream.write(f"{item} {role} {os.getpid()}\\n")
with (control / "env.jsonl").open("a") as stream:
    stream.write(json.dumps({k: v for k, v in os.environ.items() if k.startswith("HARNESS_")}) + "\\n")
count = len((control / "calls.log").read_text().splitlines())
plan = json.loads((control / "behavior.json").read_text())
behavior = plan[count - 1] if count <= len(plan) else "ok"

def commit(path, text):
    Path(path).write_text(text)
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", f"{item}: {behavior}"], check=True)

def verdict(value, category=None):
    Path(report).parent.mkdir(parents=True, exist_ok=True)
    Path(report).write_text(json.dumps({"item": item, "role": role, "verdict": value,
                                        "class": category}))

if behavior == "chatter":
    Path(f"{item}.txt").write_text("partial\\n")
    child = subprocess.Popen([sys.executable, "-c",
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(600)"])
    (control / "child.pid").write_text(str(child.pid))
    while True:
        print("still working", flush=True)
        time.sleep(0.05)
if behavior == "reset":
    base = subprocess.run(["git", "rev-list", "--max-parents=0", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    subprocess.run(["git", "reset", "-q", "--hard", base], check=True)
    behavior = "ok"
if behavior == "hang":
    while True:
        Path("_workspace/progress.txt").write_text(str(time.time()))
        time.sleep(0.05)
if behavior == "slow-ok":
    time.sleep(1.5)
    behavior = "ok"
if behavior == "ok":
    commit(f"{item}.txt", "ready\\n")
    verdict("pass")
elif behavior == "pass":
    verdict("pass")
elif behavior == "dirty":
    Path(f"{item}.txt").write_text("ready\\n")
    verdict("pass")
elif behavior == "tamper":
    commit("check.py", "print('weakened')\\n")
    verdict("pass")
elif behavior == "break":
    Path("A.txt").write_text("broken\\n")
    commit(f"{item}.txt", "ready\\n")
    verdict("pass")
elif behavior == "fail":
    verdict("fail", "contract-shape")
elif behavior == "crash":
    print('Execution failed: Model "gone-model" is not available.')
    sys.exit(1)
"""


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.control = Path(temp.name)
        self.root = self.control / "repo"
        self.root.mkdir()
        self.fake = self.control / "fake.py"
        self.fake.write_text(FAKE_WORKER)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "runner@example.invalid")
        self.git("config", "user.name", "Runner Test")
        (self.root / ".gitignore").write_text("_workspace/\n")
        (self.root / "check.py").write_text(
            "import sys\nfrom pathlib import Path\n"
            "item = sys.argv[1]\n"
            "if Path(f'{item}.txt').read_text() != 'ready\\n': raise SystemExit('not ready')\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.base = self.git("rev-parse", "HEAD").strip()
        self.behave([])

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True,
                              text=True).stdout

    def behave(self, plan):
        (self.control / "behavior.json").write_text(json.dumps(plan))

    def calls(self):
        log = self.control / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def setup_run(self, items=("A",), needs=(), launcher=None, **settings):
        tasks = self.root / "_workspace/tasks"
        tasks.mkdir(parents=True, exist_ok=True)
        for item in items:
            (tasks / f"{item}.md").write_text(f"Create {item}.txt containing 'ready'.\n")
        config = {"mode": "dispatch", "budget_seconds": 120, "stall_seconds": 5,
                  "poll_seconds": 0.05, "protect": ["check.py"],
                  "launcher": launcher or [sys.executable, str(self.fake), "{item}", "{role}",
                                           "{report}"],
                  "checks": {item: [sys.executable, "check.py", item] for item in items}}
        config.update(settings)
        (self.root / "_workspace/runner.json").write_text(json.dumps(config))
        args = ["plan", *items, "--base", self.base]
        for spec in needs:
            args += ["--needs", spec]
        self.evolution(*args)

    def evolution(self, *args):
        result = subprocess.run([sys.executable, "-B", EVOLUTION, *args], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def env(self, **extra):
        return {**os.environ, "FAKE_CONTROL": str(self.control), **extra}

    def runner(self, *args, code=0, env=None):
        result = subprocess.run([sys.executable, "-B", RUNNER, *args], cwd=self.root,
                                capture_output=True, text=True, env=env or self.env(), timeout=120)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def spawn(self, *args):
        return subprocess.Popen([sys.executable, "-B", RUNNER, *args], cwd=self.root,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=self.env())

    def journal(self):
        path = self.root / "_workspace/runner/journal.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def wait_for(self, predicate, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        self.fail("condition not reached")

    def snapshot(self):
        return {str(p.relative_to(self.root)): (p.read_bytes() if p.is_file() else None)
                for p in self.root.rglob("*") if ".git" not in p.parts}

    def assert_pid_gone(self, pid):
        self.wait_for(lambda: subprocess.run(["kill", "-0", str(pid)],
                                             capture_output=True).returncode != 0)

    def test_workers_are_attributed_for_traces_and_traces_are_not_progress(self):
        self.setup_run()
        self.behave(["ok"])
        self.assertEqual(self.runner("wake")["action"], "complete")
        dispatch = next(r for r in self.journal() if r["kind"] == "dispatch")
        env = json.loads((self.control / "env.jsonl").read_text())
        self.assertEqual(env, {"HARNESS_RUN_ID": dispatch["session"], "HARNESS_ITEM": "A",
                               "HARNESS_ROLE": dispatch["role"], "HARNESS_DISPATCH": dispatch["id"],
                               "HARNESS_PARENT": "runner"})

        def fingerprint():
            code = f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import runner; print(runner.fingerprint())"
            return subprocess.run([sys.executable, "-B", "-c", code], cwd=self.root, check=True,
                                  capture_output=True, text=True).stdout

        before = fingerprint()
        shard = self.root / "_workspace/traces/run/lead-w.jsonl"
        shard.parent.mkdir(parents=True)
        shard.write_text('{"event": "message"}\n')
        self.assertEqual(fingerprint(), before)
        (self.root / "_workspace/notes.md").write_text("progress\n")
        self.assertNotEqual(fingerprint(), before)

    def test_observe_and_disabled_dispatch_write_nothing(self):
        self.setup_run(("A", "B"), needs=("B=A",))
        before = self.snapshot()
        report = self.runner("observe")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((report["would"], report["item"], report["route"]), ("dispatch", "A", "build"))
        self.assertTrue(report["brief"])
        config = json.loads((self.root / "_workspace/runner.json").read_text())
        (self.root / "_workspace/runner.json").write_text(json.dumps({**config, "mode": "observe"}))
        before = self.snapshot()
        self.assertIn("dispatch is off", self.runner("wake")["reason"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.calls(), [])

    def test_duplicate_wakes_dispatch_once_and_complete_runs_stay_complete(self):
        self.setup_run(("A", "B"), needs=("B=A",))
        self.behave(["slow-ok", "ok"])
        first = self.spawn("wake")
        self.wait_for(lambda: any(r["kind"] == "dispatch" for r in self.journal()))
        self.assertEqual(self.runner("wake")["action"], "busy")
        out, err = first.communicate(timeout=60)
        self.assertEqual(first.returncode, 0, out + err)
        self.assertEqual(json.loads(out)["action"], "complete")
        self.assertEqual([c.split()[0] for c in self.calls()], ["A", "B"])
        nxt = self.evolution("next")
        self.assertTrue(nxt["worklist_complete"])
        self.assertIsNone(nxt["session"]["owner"])
        self.assertEqual(self.runner("wake")["action"], "complete")
        self.assertEqual(len(self.calls()), 2)

    def test_progress_without_artifacts_is_caught_and_replaced(self):
        self.setup_run(stall_seconds=0.6)
        self.behave(["chatter", "ok"])
        self.assertEqual(self.runner("wake")["action"], "complete")
        first_pid = int(self.calls()[0].split()[2])
        self.assert_pid_gone(first_pid)
        self.assert_pid_gone(int((self.control / "child.pid").read_text()))
        status = self.evolution("status")
        self.assertEqual([(f["gate"], f["class"], f["role"]) for f in status["findings"]],
                         [("heartbeat", "stalled-worker", "implementer")])
        self.assertEqual(status["items"]["A"]["action"], "done")
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("harness-runner", self.git("stash", "list"))
        log = next(r["log"] for r in self.journal() if r["kind"] == "dispatch")
        self.assertIn("still working", (self.root / log).read_text())

    def test_interrupted_run_keeps_remaining_budget_and_recovers(self):
        self.setup_run(budget_seconds=60)
        self.behave(["slow-ok", "ok"])
        crashed = self.spawn("wake")
        self.wait_for(lambda: any(r["kind"] == "dispatch" for r in self.journal()))
        time.sleep(0.3)
        crashed.send_signal(signal.SIGKILL)
        crashed.communicate()
        self.assert_pid_gone(int(self.calls()[0].split()[2]))
        stale = self.evolution("status")["session"]
        self.assertTrue(stale["owner"].startswith("runner-"))
        self.assertEqual(self.runner("wake")["action"], "complete")
        kinds = [r["kind"] for r in self.journal()]
        self.assertIn("interrupted", kinds)
        self.assertIn("recover", kinds)
        session = self.evolution("status")["session"]
        self.assertEqual(session["budget_seconds"], 60)
        self.assertGreaterEqual(session["active_seconds"], stale["active_seconds"])
        self.assertGreater(session["remaining_seconds"], 0)
        self.assertTrue(self.evolution("next")["worklist_complete"])

    def test_cancellation_stops_worker_pauses_item_and_ends_session(self):
        self.setup_run()
        self.behave(["hang"])
        runner = self.spawn("wake")
        self.wait_for(lambda: (self.root / "_workspace/progress.txt").exists())
        runner.send_signal(signal.SIGTERM)
        out, _ = runner.communicate(timeout=30)
        self.assertEqual(runner.returncode, 128 + signal.SIGTERM)
        self.assertEqual(json.loads(out)["action"], "cancelled")
        self.assert_pid_gone(int(self.calls()[0].split()[2]))
        status = self.evolution("status")
        self.assertEqual(status["items"]["A"]["action"], "paused")
        self.assertIsNone(status["session"]["owner"])
        self.assertEqual(self.runner("wake", code=3)["action"], "needs-owner")
        self.assertEqual(len(self.calls()), 1)

    def test_paused_escalated_held_and_inconsistent_work_is_not_resumed(self):
        self.setup_run(("A", "B"))
        self.behave(["fail"] * 4)
        result = self.runner("wake", code=3)
        self.assertEqual(result["action"], "needs-owner")
        self.assertEqual(self.evolution("status")["items"]["A"]["action"], "escalate")
        self.assertEqual(len(self.calls()), 4)
        self.assertEqual(self.runner("wake", code=3)["action"], "needs-owner")

        before = self.snapshot()
        held = self.runner("wake", env=self.env(HARNESS_RUNNER_HOLD="1"))
        self.assertEqual(held["action"], "hold")
        self.runner("hold", "--reason", "owner review")
        before = self.snapshot()
        self.assertEqual(self.runner("wake")["action"], "hold")
        self.assertEqual(self.runner("observe")["action"], "hold")
        self.assertEqual(self.snapshot(), before)
        (self.root / "_workspace/runner/HOLD").unlink()

        (self.root / "check.py").write_text("print('edited')\n")
        result = self.runner("wake", code=3)
        self.assertEqual(result["action"], "inconsistent")
        self.assertIn("uncommitted", result["reason"])
        self.assertEqual(len(self.calls()), 4)

    def test_hold_during_dispatch_ends_worker_and_stops_the_clock(self):
        self.setup_run()
        self.behave(["hang", "ok"])
        runner = self.spawn("wake")
        self.wait_for(lambda: (self.root / "_workspace/progress.txt").exists())
        trail = self.root / "_workspace/decisions.tsv"
        frozen = trail.read_bytes()
        self.runner("hold", "--reason", "owner wants a look")
        out, err = runner.communicate(timeout=30)
        self.assertEqual(runner.returncode, 0, out + err)
        self.assertEqual(json.loads(out)["action"], "hold")
        self.assert_pid_gone(int(self.calls()[0].split()[2]))
        self.assertEqual(trail.read_bytes(), frozen)
        held = self.evolution("status")["session"]
        self.assertIsNone(held["owner"])
        time.sleep(1.2)
        self.assertEqual(self.evolution("status")["session"]["active_seconds"],
                         held["active_seconds"])
        self.assertEqual(self.runner("wake")["action"], "hold")
        (self.root / "_workspace/runner/HOLD").unlink()
        self.assertEqual(self.runner("wake")["action"], "complete")
        self.assertEqual(len(self.calls()), 2)

    def test_missing_output_is_recorded_instead_of_redispatched_forever(self):
        self.setup_run()
        packet = self.root / "_workspace/audit"
        packet.mkdir(parents=True)
        plan = {"base": self.base, "needs": {}, "gates": [],
                "items": {"A": {"check": [sys.executable, "check.py", "A"],
                                "files": ["A-out.txt"]}},
                "gate_files": {"check.py": sha(self.root / "check.py")}}
        (packet / "plan.json").write_text(json.dumps(plan))
        self.evolution("preflight", "--plan-sha256", sha(packet / "plan.json"))
        self.behave(["ok"] * 6)
        self.assertEqual(self.runner("wake", code=3)["action"], "needs-owner")
        status = self.evolution("status")
        self.assertEqual(status["items"]["A"]["action"], "escalate")
        self.assertEqual({f["class"] for f in status["findings"]}, {"missing-output"})
        self.assertEqual(self.runner("wake", code=3)["action"], "needs-owner")
        self.assertEqual(len(self.calls()), 4)

    def test_later_worker_rewriting_verified_work_stops_the_same_wake(self):
        self.setup_run(("A", "B"))
        self.behave(["ok", "reset"])
        result = self.runner("wake", code=3)
        self.assertEqual(result["action"], "inconsistent")
        self.assertIn("verified commits for A were rewritten", result["reason"])
        self.assertNotIn("close", [r["kind"] for r in self.journal()])

    def test_lost_permissions_and_missing_launcher_stop_without_dispatch(self):
        self.setup_run(launcher=[str(self.control / "missing-launcher"), "{prompt}"])
        log = self.root / "_workspace/evolution.jsonl"
        log.chmod(0o444)
        before = log.read_bytes()
        result = self.runner("wake", code=3)
        self.assertIn("lost write permission", result["reason"])
        self.assertEqual(log.read_bytes(), before)
        log.chmod(0o644)
        result = self.runner("wake", code=3)
        self.assertEqual(result["action"], "paused")
        self.assertIn("launcher unavailable", self.evolution("status")["items"]["A"]["reason"])
        self.assertIsNone(self.evolution("status")["session"]["owner"])

    def test_exhausted_budget_stops_worker_and_later_wakes(self):
        self.setup_run(budget_seconds=1)
        self.behave(["hang"])
        result = self.runner("wake", code=3)
        self.assertEqual(result["action"], "exhausted")
        self.assert_pid_gone(int(self.calls()[0].split()[2]))
        session = self.evolution("status")["session"]
        self.assertIsNone(session["owner"])
        self.assertEqual(session["remaining_seconds"], 0)
        self.assertEqual(self.runner("wake", code=3)["action"], "exhausted")
        self.assertEqual(len(self.calls()), 1)

    def test_changed_gate_and_uncommitted_work_never_pass(self):
        self.setup_run(("A", "B"))
        self.behave(["dirty", "ok", "tamper"])
        result = self.runner("wake", code=3)
        self.assertEqual(result["action"], "gate-changed")
        status = self.evolution("status")
        self.assertEqual(status["items"]["A"]["action"], "done")
        self.assertEqual([f["class"] for f in status["findings"]], ["uncommitted-work"])
        self.assertIn("harness-runner", self.git("stash", "list"))
        self.assertIn("protected gate changed", status["items"]["B"]["reason"])
        self.assertEqual(self.runner("wake", code=3)["action"], "gate-changed")
        self.runner("hold", "--reason", "owner reviews the gate")
        accepted = self.runner("rebaseline", "--decision", "owner accepts the new check")
        self.assertEqual(accepted["action"], "rebaseline")
        self.assertEqual(self.journal()[-1]["decision"], "owner accepts the new check")

    def test_worker_exit_without_side_effects_names_the_cause(self):
        self.setup_run(stages=["implementer", "qa"])
        self.behave(["ok", "crash"] * 4)
        self.assertEqual(self.runner("wake", code=3)["action"], "needs-owner")
        status = self.evolution("status")
        self.assertEqual(status["items"]["A"]["action"], "escalate")
        # The crashed QA worker, not the implementer it was checking, owns the finding.
        self.assertEqual({(f["class"], f["role"]) for f in status["findings"]},
                         {("worker-exit", "qa")})
        trail = (self.root / "_workspace/decisions.tsv").read_text()
        self.assertIn('exit 1: Execution failed: Model "gone-model" is not available.', trail)

    def test_failed_close_is_not_retried_until_head_changes(self):
        self.setup_run(("A", "B"))
        self.behave(["ok", "break"])
        result = self.runner("wake", code=3)
        self.assertEqual(result["action"], "needs-owner")
        self.assertIn("A fails on the final revision", result["reason"])
        spent = self.evolution("status")["session"]["active_seconds"]
        before = self.snapshot()
        self.assertIn("close failed", self.runner("wake", code=3)["reason"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.evolution("status")["session"]["active_seconds"], spent)
        (self.root / "A.txt").write_text("ready\n")
        self.git("commit", "-qam", "owner: restore A")
        self.assertEqual(self.runner("wake")["action"], "complete")
        self.assertEqual(len(self.calls()), 2)

    def test_patch_id_preserves_clean_rebases_and_refuses_rewritten_work(self):
        self.setup_run(("A", "B"))
        self.behave(["ok", "ok"])
        self.assertEqual(self.runner("wake", "--once")["action"], "dispatched-once")
        self.git("commit", "-q", "--amend", "-m", "A: reworded during rebase")
        self.assertEqual(self.runner("observe")["would"], "dispatch")
        self.assertEqual(self.runner("wake")["action"], "complete")
        self.assertIn("preserved", [r["kind"] for r in self.journal()])
        self.git("reset", "-q", "--hard", "HEAD~2")
        (self.root / "A.txt").write_text("ready\n")
        (self.root / "extra.txt").write_text("rewritten\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "A: different patch")
        result = self.runner("wake", code=3)
        self.assertEqual(result["action"], "inconsistent")
        self.assertIn("rewritten", result["reason"])

    def test_audited_close_produces_a_certifiable_packet(self):
        self.setup_run(("A", "B"), needs=("B=A",), stages=["implementer", "qa"])
        packet = self.root / "_workspace/audit"
        packet.mkdir(parents=True)
        plan = {"base": self.base, "needs": {"B": ["A"]}, "gates": [],
                "items": {key: {"check": [sys.executable, "check.py", key], "files": [f"{key}.txt"]}
                          for key in ("A", "B")},
                "gate_files": {"check.py": sha(self.root / "check.py")}}
        (packet / "plan.json").write_text(json.dumps(plan))
        pin = sha(packet / "plan.json")
        self.evolution("preflight", "--plan-sha256", pin)
        self.behave(["ok", "pass", "ok", "fail", "ok", "pass"])
        result = self.runner("wake")
        self.assertEqual(result["action"], "complete")
        self.assertEqual(self.evolution("next")["certification"], "not_checked")
        revision = self.git("rev-parse", "HEAD").strip()
        self.assertIn(revision, result["audit"])

        def audit(clean):
            run = subprocess.run([sys.executable, "-B", AUDIT, "--revision", revision,
                                  "--plan-sha256", pin], cwd=self.root, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0 if clean else 1, run.stdout + run.stderr)
            return json.loads(run.stdout)

        first = audit(False)
        self.assertEqual([gap["evidence"] for gap in first["attention"]],
                         ["_workspace/audit/review.json"])
        (packet / "review.json").write_text(json.dumps({
            "reviewer": "fixture", "checked_originals": True, "revision": revision,
            "verdict": "approve", "evidence_sha256": first["evidence_sha256"]}))
        brief = audit(True)
        self.assertEqual((brief["certification"], brief["landed"]), ("certified", ["A", "B"]))
        findings = self.evolution("status")["findings"]
        self.assertEqual([(f["item"], f["gate"], f["class"], f["role"]) for f in findings],
                         [("B", "qa", "contract-shape", "implementer")])

        # An owner row needs the owner's own export line, which a later close keeps.
        row = subprocess.run([sys.executable, "-B", SCRIPTS / "decisions.py", "add", "--phase",
                              "review", "--item", "B", "--decision", "keep cli as is", "--why",
                              "owner read the diff", "--evidence", "owner:note-1", "--result",
                              "recorded"], cwd=self.root, capture_output=True, text=True,
                             check=True)
        owner = {"source": "owner:note-1", "kind": "decision", "item": "B",
                 "decision": "keep cli as is", "result": "recorded", "row": json.loads(row.stdout)["id"]}
        with (packet / "transcript.jsonl").open("a") as stream:
            stream.write(json.dumps(owner) + "\n")
        self.git("commit", "-q", "--allow-empty", "-m", "owner: note")
        self.assertEqual(self.runner("wake")["action"], "complete")
        revision = self.git("rev-parse", "HEAD").strip()
        self.assertIn(json.dumps(owner), (packet / "transcript.jsonl").read_text())
        self.assertEqual([gap["evidence"] for gap in audit(False)["attention"]],
                         ["_workspace/audit/review.json"])


if __name__ == "__main__":
    unittest.main()
