import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/harness/scripts"
sys.path.insert(0, str(SCRIPTS))
import decisions  # noqa: E402


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_jsonl(path, records):
    path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")


class AuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        work = self.root / "_workspace"
        packet = work / "audit"
        (packet / "reports").mkdir(parents=True)
        self.log, self.trail = work / "evolution.jsonl", work / "decisions.tsv"
        self.export, self.plan = packet / "transcript.jsonl", packet / "plan.json"
        self.review = packet / "review.json"
        self.report = packet / "reports/A.json"
        self.gate = self.root / "verify.py"
        self.gate.write_text("from pathlib import Path\n"
                             "assert Path('product.txt').read_text() == 'ready\\n'\n"
                             "Path('executed').touch()\n")
        self.product = self.root / "product.txt"
        self.product.write_text("ready\n")
        command = [sys.executable, "verify.py"]
        self.plan.write_text(json.dumps({
            "base": "base", "items": {"A": {"check": command, "files": ["product.txt"]}},
            "needs": {}, "gates": ["owner"], "gate_files": {"verify.py": sha(self.gate)},
        }))
        self.pin = sha(self.plan)
        self.history = [
            {"op": "plan", "items": ["A"], "gates": ["owner"], "base": "base"},
            {"op": "start", "item": "A", "check": command},
            {"op": "finish", "item": "A", "check": command, "exit": 0,
             "evidence": "_workspace/audit/reports/A.json"},
            {"op": "approve", "gate": "owner", "decision": "ship"},
        ]
        write_jsonl(self.log, self.history)
        self.report.write_text(json.dumps({"item": "A", "revision": "head", "verdict": "pass",
                                           "run": "call1", "files": {"product.txt": "read1"}}))
        self.events = [
            {"source": "call1", "kind": "run", "item": "A", "revision": "head",
             "check": command, "exit": 0},
            {"source": "read1", "kind": "file", "item": "A", "revision": "head",
             "path": "product.txt", "sha256": sha(self.product)},
            {"source": "turn1", "kind": "decision", "item": "A", "decision": "gate passed",
             "row": "1", "result": "passed", "support": "call1"},
            {"source": "turn2", "kind": "decision", "item": "A", "decision": "output checked",
             "row": "2", "result": "checked", "support": "read1"},
            {"source": "turn3", "kind": "approval", "gate": "owner", "decision": "ship",
             "revision": "head"},
        ]
        write_jsonl(self.export, self.events)
        for event in self.events[2:4]:
            decisions.append_row(self.trail, {"phase": "verify", "why": "local check", "item": "A",
                                              "decision": event["decision"], "result": event["result"],
                                              "evidence": event["source"]})

    def audit(self, clean=False):
        result = subprocess.run([sys.executable, SCRIPTS / "audit.py", "--revision", "head",
                                 "--plan-sha256", self.pin], text=True, capture_output=True, cwd=self.root)
        self.assertEqual(result.returncode, 0 if clean else 1, result.stderr + result.stdout)
        brief = json.loads(result.stdout)
        self.assertEqual(brief["clean"], clean, brief)
        self.assertEqual(bool(brief["attention"]), not clean, brief)
        self.assertFalse((self.root / "executed").exists())
        return brief

    def sign(self):
        brief = self.audit()
        self.assertTrue(brief["evidence_sha256"], brief)
        self.assertIn("review.json", brief["attention"][0]["evidence"])
        self.review.write_text(json.dumps({"reviewer": "fixture", "checked_originals": True,
                                           "revision": "head", "verdict": "approve",
                                           "evidence_sha256": brief["evidence_sha256"]}))

    def evolution(self, *args, error=None):
        before = self.log.read_bytes()
        result = subprocess.run([sys.executable, SCRIPTS / "evolution.py", *args], cwd=self.root,
                                capture_output=True, text=True)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            self.assertEqual(self.log.read_bytes(), before)
            self.assertFalse((self.root / "executed").exists())
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_preflight_refuses_inconsistent_inputs_before_dispatch(self):
        write_jsonl(self.log, self.history[:1])
        plan = json.loads(self.plan.read_bytes())
        for output, error in (("verify.py", "protected"), ("../product.txt", "project-relative")):
            plan["items"]["A"]["files"] = [output]
            self.plan.write_text(json.dumps(plan))
            self.evolution("preflight", "--plan-sha256", sha(self.plan), error=error)
        plan["items"]["A"]["files"] = ["not-created-yet.txt"]
        plan["needs"] = {"A": ["unknown"]}
        self.plan.write_text(json.dumps(plan))
        self.evolution("preflight", "--plan-sha256", sha(self.plan), error="unknown dependency")
        plan["needs"] = {}
        self.plan.write_text(json.dumps(plan))
        self.evolution("preflight", "--plan-sha256", self.pin, error="fingerprint")
        self.evolution("preflight", "--plan-sha256", sha(self.plan))
        self.gate.write_text("pass\n")
        self.evolution("start", "A", "--role", "builder", "--", sys.executable, "verify.py",
                       error="gate file changed")

    def test_preflight_persists_and_blocks_unsupported_finish_before_execution(self):
        write_jsonl(self.log, self.history[:1])
        self.evolution("preflight", "--plan-sha256", self.pin)
        check = ("--", sys.executable, "verify.py")
        self.evolution("start", "A", *check, error="--role")
        self.evolution("start", "A", "--role", "builder", "--", "other", error="command")
        self.evolution("start", "A", "--role", "builder", *check)
        self.evolution("finish", "A", "--evidence", "pinned:A-pass", *check, error="reports/A.json")
        finish = ("finish", "A", "--evidence", "_workspace/audit/reports/A.json", *check)
        original = self.report.read_bytes()
        self.report.unlink()
        self.evolution(*finish, error="missing")
        self.report.write_text(json.dumps({**json.loads(original), "files": {}}))
        self.evolution(*finish, error="incomplete")
        self.report.write_bytes(original)
        self.evolution(*finish)
        self.assertTrue((self.root / "executed").exists())
        (self.root / "executed").unlink()
        self.evolution("approve", "owner", "--decision", "ship")
        self.assertEqual(self.evolution("status")["roles"]["builder"]["finished"], 1)
        self.sign()
        self.audit(clean=True)

    @unittest.skipUnless(os.name == "posix", "session ownership requires file locking")
    def test_clocked_delivery_needs_stopped_writers_and_current_review(self):
        write_jsonl(self.log, self.history[:1])
        self.evolution("preflight", "--plan-sha256", self.pin)
        first, second = ("--session", "first"), ("--session", "second")
        self.evolution(*first, "session-start", "--budget-seconds", "300")
        check = ("--", sys.executable, "verify.py")
        self.evolution(*first, "start", "A", "--role", "builder", *check)
        self.evolution(*first, "pause", "A", "--reason", "handoff")
        self.evolution(*first, "session-stop", "--note", "resume A on head")
        self.evolution(*second, "session-start")
        self.evolution(*second, "resume", "A", "--decision", "tree reconciled")
        finish = ("finish", "A", "--evidence", "_workspace/audit/reports/A.json", *check)
        self.evolution(*first, *finish, error="active session")
        self.evolution(*second, *finish)
        (self.root / "executed").unlink()
        self.assertFalse(self.evolution("next")["worklist_complete"])
        self.evolution(*second, "approve", "owner", "--decision", "ship")
        self.assertIn("session-stop", self.audit()["attention"][0]["recommendation"])
        self.evolution(*second, "session-stop", "--note", "ready for review")
        delivered = self.evolution("next")
        self.assertTrue(delivered["worklist_complete"])
        self.assertIsNone(delivered["milestone_complete"])
        self.assertEqual(delivered["certification"], "not_checked")
        self.assertEqual(self.audit()["certification"], "blocked")
        self.sign()
        self.assertEqual(self.audit(clean=True)["certification"], "certified")
        self.review.write_text(json.dumps({**json.loads(self.review.read_bytes()), "revision": "old"}))
        self.assertEqual(self.audit()["certification"], "blocked")
        self.assertEqual(self.evolution("next"), delivered)

    def test_complete_fixture_is_read_only_and_signoff_expires_with_evidence(self):
        self.log.unlink()

        def run(*args):
            subprocess.run([sys.executable, SCRIPTS / "evolution.py", *args], cwd=self.root,
                           capture_output=True, check=True)

        run("plan", "A", "--base", "base", "--gate", "owner")
        run("start", "A", "--", sys.executable, "verify.py")
        run("finish", "A", "--evidence", "_workspace/audit/reports/A.json",
            "--", sys.executable, "verify.py")
        run("approve", "owner", "--decision", "ship")
        (self.root / "executed").unlink()  # Only finish, never the audit, should run the check.
        self.sign()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        brief = self.audit(clean=True)
        self.assertEqual(brief["landed"], ["A"])
        self.assertFalse(brief["decisions_waiting_on_you"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        decisions.append_row(self.trail, {"phase": "session", "item": "-", "decision": "start",
                                          "why": "new session"})
        self.assertIn("stale", self.audit()["attention"][0]["detail"])

    def test_review_must_cover_originals_and_the_final_revision(self):
        self.sign()
        approved = json.loads(self.review.read_bytes())
        for mutation in ({"checked_originals": 1}, {"revision": "old"}, {"verdict": "reject"}):
            with self.subTest(mutation=mutation):
                self.review.write_text(json.dumps({**approved, **mutation}))
                self.assertIn("review.json", self.audit()["attention"][0]["evidence"])

    def test_missing_planned_item_and_missing_approval(self):
        write_jsonl(self.log, self.history[:1])
        brief = self.audit()
        self.assertIsNone(brief["evidence_sha256"])
        self.assertIn("planned item not verified", str(brief["attention"]))
        self.assertIn("pending approval", str(brief["attention"]))
        for choice in brief["decisions_waiting_on_you"]:
            self.assertTrue(choice["evidence"] and choice["recommendation"] and choice["risk"])

    def test_dropping_scope_invalidates_the_pinned_audit_plan(self):
        pinned = json.loads(self.plan.read_text())
        pinned["items"]["B"] = {"check": [sys.executable, "verify.py"], "files": []}
        self.plan.write_text(json.dumps(pinned))
        self.pin = sha(self.plan)
        write_jsonl(self.log, [
            {"op": "plan", "items": ["A", "B"], "gates": ["owner"], "base": "base"},
            {"op": "drop", "item": "B", "decision": "owner descoped B"},
        ])
        result = subprocess.run([sys.executable, SCRIPTS / "audit.py", "--revision", "head",
                                 "--plan-sha256", self.pin], text=True, capture_output=True, cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        brief = json.loads(result.stdout)
        self.assertIn("ledger differs from the frozen worklist", brief["attention"][0]["detail"])

    def test_claims_require_actual_matching_export_records_before_review(self):
        for index, mutation in ((0, None), (0, {"exit": False}), (0, {"exit": 1}),
                                (0, {"check": ["other"]}), (1, {"path": "another.txt"}),
                                (2, {"decision": "unrelated"}), (2, {"support": "read1"}),
                                (3, {"support": "call1"}), (4, {"revision": "old"})):
            with self.subTest(index=index, mutation=mutation):
                records = [dict(event) for event in self.events]
                if mutation is None:
                    del records[index]
                else:
                    records[index].update(mutation)
                write_jsonl(self.export, records)
                brief = self.audit()
                self.assertIsNone(brief["evidence_sha256"], brief)
                self.assertNotIn("review.json", str(brief["attention"]))

    def test_edited_gate_command_or_gate_contents_or_frozen_plan(self):
        for event in self.history[1:3]:
            event["check"] = ["other"]
        write_jsonl(self.log, self.history)
        self.assertIn("changed gate", str(self.audit()["attention"]))
        self.gate.write_text("pass\n")
        self.assertIn("gate file changed", str(self.audit()["attention"]))
        self.plan.write_bytes(self.plan.read_bytes() + b"\n")
        self.assertIn("fingerprint", str(self.audit()["attention"]))

    def test_missing_report_changed_file_and_unsupported_success(self):
        original = self.report.read_bytes()
        self.report.unlink()
        self.assertIn("reports/A.json", str(self.audit()["attention"]))
        self.report.write_bytes(original)
        self.product.write_text("replaced\n")
        self.assertIn("product.txt", str(self.audit()["attention"]))
        self.product.write_text("ready\n")
        decisions.append_row(self.trail, {"item": "A", "phase": "verify", "decision": "more checks",
                                          "why": "claimed", "result": "passed", "evidence": "missing"})
        self.assertIn("decisions.tsv:id=3", str(self.audit()["attention"]))

    def test_superseding_correction_requires_evidence_without_rewriting_history(self):
        before = self.trail.read_bytes()
        row = {"item": "A", "phase": "audit", "decision": "withdraw extra claim",
               "why": "not needed", "result": "discarded", "evidence": "turn4", "supersedes": "2"}
        decisions.append_row(self.trail, row)
        self.assertIn("decisions.tsv:id=3", str(self.audit()["attention"]))
        self.events[3] = {"source": "turn4", "kind": "decision", "item": "A", "row": "3",
                          "decision": row["decision"], "result": "discarded"}
        write_jsonl(self.export, self.events)
        self.sign()
        self.assertIn("_workspace/decisions.tsv:id=2", self.audit(clean=True)["discarded"])
        self.assertTrue(self.trail.read_bytes().startswith(before))

    def test_truncated_ambiguous_and_linked_inputs_never_pass(self):
        for path in (self.trail, self.log, self.export):
            data = path.read_bytes()
            path.write_bytes(data[:-1])
            self.assertIn("truncated", str(self.audit()["attention"]))
            path.write_bytes(data)
        write_jsonl(self.export, self.events + self.events[:1])
        self.assertIn("duplicate", str(self.audit()["attention"]))
        self.export.unlink()
        self.export.symlink_to(self.log)
        self.assertIn("linked", str(self.audit()["attention"]))
