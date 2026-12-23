import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/harness/scripts"))

import visualizer  # noqa: E402

CHECK = ["python3", "-c", "pass"]
PLAN = {"op": "plan", "items": ["a", "b"], "gates": ["owner-review"], "needs": {}, "base": None,
        "amend": False, "decision": None}


def write_ledger(root: Path, events: list, raw: bytes = b"") -> None:
    folder = root / "_workspace"
    folder.mkdir(exist_ok=True)
    data = b"".join(json.dumps(event).encode() + b"\n" for event in events)
    (folder / "evolution.jsonl").write_bytes(data + raw)


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "dir"
            for p in sorted(root.rglob("*"))}


class StateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_plan_with_gate_needs_attention(self):
        write_ledger(self.root, [{"op": "start", "item": "a", "check": CHECK}, PLAN])
        state = visualizer.build_state(self.root)
        self.assertEqual(state["next"]["pending_approvals"], ["owner-review"])
        self.assertIn(("approval", "owner-review"), [(a["kind"], a["item"]) for a in state["attention"]])
        self.assertFalse(state["next"]["milestone_complete"])

    def test_delivered_audited_worklist_does_not_announce_certification(self):
        write_ledger(self.root, [dict(PLAN, items=["a"], gates=[]),
                                 {"op": "preflight", "plan_sha256": "a" * 64},
                                 {"op": "start", "item": "a", "role": "builder", "check": CHECK},
                                 {"op": "finish", "item": "a", "check": CHECK, "exit": 0,
                                  "evidence": "_workspace/audit/reports/a.json"}])
        state = visualizer.build_state(self.root)
        self.assertTrue(state["next"]["worklist_complete"])
        self.assertIsNone(state["next"]["milestone_complete"])
        self.assertIn("audit", [a["kind"] for a in state["attention"]])

    def test_dropped_items_remain_visible_and_are_excluded_from_active_work(self):
        plan = dict(PLAN, items=["a", "b", "c"], gates=[], needs={"b": ["a"]})
        write_ledger(self.root, [plan,
                                 {"op": "drop", "item": "b", "decision": "owner descoped B"},
                                 {"op": "drop", "item": "a", "decision": "owner descoped A"}])
        state = visualizer.build_state(self.root)
        self.assertEqual(state["next"]["planned"], 1)
        self.assertEqual(state["next"]["dropped"],
                         {"b": "owner descoped B", "a": "owner descoped A"})
        self.assertFalse(state["next"]["milestone_complete"])

    def test_truncated_last_line_is_error_and_keeps_state(self):
        write_ledger(self.root, [{"op": "start", "item": "a", "check": CHECK}], raw=b'{"op": "star')
        state = visualizer.build_state(self.root)
        self.assertIn("a", state["ledger"]["items"])
        self.assertEqual(state["ledger_error"]["line"], 2)
        self.assertIn("ledger_error", [a["kind"] for a in state["attention"]])

    def test_complete_but_unterminated_last_line_is_only_a_warning(self):
        event = json.dumps({"op": "start", "item": "b", "check": CHECK}).encode()
        write_ledger(self.root, [{"op": "start", "item": "a", "check": CHECK}], raw=event)
        state = visualizer.build_state(self.root)
        self.assertEqual(list(state["ledger"]["items"]), ["a"])
        self.assertTrue(state["ledger_warning"])
        self.assertIsNone(state["ledger_error"])

    def test_rejected_finish_does_not_count_as_done(self):
        plan = dict(PLAN, items=["a"], gates=[])
        write_ledger(self.root, [{"op": "start", "item": "a", "check": CHECK}, plan,
                                 {"op": "finish", "item": "a", "check": CHECK, "exit": 0, "evidence": ""}])
        state = visualizer.build_state(self.root)
        self.assertEqual(state["ledger_error"]["line"], 3)
        self.assertEqual(state["ledger"]["finished"], 0)
        self.assertNotEqual(state["ledger"]["items"]["a"]["action"], "done")
        self.assertFalse(state["next"]["milestone_complete"])

    def test_unreportable_event_is_an_error_not_a_crash(self):
        write_ledger(self.root, [{"op": "start", "item": "a", "check": CHECK},
                                 {"op": "start", "item": "b", "check": CHECK, "role": ["x"]}])
        state = visualizer.build_state(self.root)
        self.assertEqual(state["ledger_error"]["line"], 2)
        self.assertEqual(list(state["ledger"]["items"]), ["a"])
        json.dumps(state)

    def test_corrupt_middle_line_stops_replay(self):
        folder = self.root / "_workspace"
        folder.mkdir()
        good = json.dumps({"op": "start", "item": "a", "check": CHECK})
        later = json.dumps({"op": "start", "item": "b", "check": CHECK})
        (folder / "evolution.jsonl").write_text(f"{good}\nnot json\n{later}\n")
        state = visualizer.build_state(self.root)
        self.assertEqual(state["ledger_error"]["line"], 2)
        self.assertEqual(list(state["ledger"]["items"]), ["a"])
        self.assertEqual(state["ledger"]["finished"], 0)
        self.assertEqual(state["attention"][0]["kind"], "ledger_error")

    def test_decisions_verdicts_and_listing(self):
        folder = self.root / "_workspace"
        (folder / "evaluations/ok").mkdir(parents=True)
        (folder / "evaluations/bad").mkdir()
        (folder / "evaluations/open").mkdir()
        (folder / "evaluations/ok/benchmark.json").write_text(json.dumps(
            {"decision": "keep", "reason": "r", "counts": {"a": 1}, "calls": 2, "cost_usd": None}))
        (folder / "evaluations/bad/benchmark.json").write_text("{")
        (folder / "decisions.tsv").write_text("wrong header\n")
        state = visualizer.build_state(self.root)
        self.assertEqual([v["run"] for v in state["verdicts"]], ["ok"])
        self.assertEqual(state["verdicts"][0]["decision"], "keep")
        self.assertEqual(state["incomplete_runs"], ["open"])
        self.assertEqual(state["unreadable_verdicts"][0]["run"], "bad")
        self.assertIn("header", state["decisions_error"])
        self.assertIn("decisions_error", [a["kind"] for a in state["attention"]])
        self.assertIn("evaluations/ok/benchmark.json", [f["path"] for f in state["files"]])

    def test_large_ledger_reports_once(self):
        write_ledger(self.root, [{"op": "start", "item": f"i{n}", "check": CHECK} for n in range(2000)])
        calls = []
        original = visualizer.evolution.Ledger.status

        def counting(ledger):
            calls.append(1)
            return original(ledger)

        visualizer.evolution.Ledger.status = counting
        self.addCleanup(setattr, visualizer.evolution.Ledger, "status", original)
        state = visualizer.build_state(self.root)
        self.assertEqual(len(state["ledger"]["items"]), 2000)
        self.assertLessEqual(len(calls), 2)

    def test_signature_watches_benchmarks_beyond_listing_cap(self):
        folder = self.root / "_workspace"
        (folder / "aaa").mkdir(parents=True)
        for number in range(visualizer.LIST_LIMIT + 5):
            (folder / "aaa" / f"{number:04}.txt").write_text("x")
        (folder / "evaluations/run").mkdir(parents=True)
        report = folder / "evaluations/run/benchmark.json"
        report.write_text("{}")
        before = visualizer.signature(self.root)
        report.write_text('{"decision": "keep"}')
        self.assertNotEqual(visualizer.signature(self.root), before)

    def test_missing_workspace_creates_nothing(self):
        state = visualizer.build_state(self.root)
        self.assertEqual(state["attention"], [])
        self.assertEqual(list(self.root.iterdir()), [])


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "project"
        (self.root / "_workspace").mkdir(parents=True)
        self.outside = Path(self.tmp.name) / "secret.txt"
        self.outside.write_text("outside")
        (self.root / "_workspace/note.txt").write_text("hello token=abc123")
        self.addCleanup(self.tmp.cleanup)

    def test_reads_and_redacts(self):
        self.assertEqual(visualizer.read_file(self.root, "note.txt")["content"], "hello token=[REDACTED]")

    def test_refuses_escapes(self):
        os.symlink(self.outside, self.root / "_workspace/link.txt")
        for bad in ("../secret.txt", str(self.outside), "", ".", "link.txt", "a/../../secret.txt"):
            with self.assertRaises(ValueError, msg=bad):
                visualizer.resolve_file(self.root, bad)
        names = [f["path"] for f in visualizer.build_state(self.root)["files"]]
        self.assertNotIn("link.txt", names)

    def test_caps_size_and_refuses_binary(self):
        (self.root / "_workspace/big.txt").write_text("x" * (visualizer.FILE_LIMIT + 10))
        (self.root / "_workspace/bin.dat").write_bytes(b"ab\0cd")
        big = visualizer.read_file(self.root, "big.txt")
        self.assertTrue(big["truncated"])
        self.assertIn("truncated", big["content"])
        with self.assertRaises(ValueError):
            visualizer.read_file(self.root, "bin.dat")


class RedactTests(unittest.TestCase):
    def test_patterns(self):
        cases = {
            "AKIAABCDEFGHIJKLMNOP": "AKIA",
            "ghp_" + "a" * 24: "ghp_",
            "github_pat_" + "B" * 30: "github_pat_",
            "Authorization: Bearer abc.def-123": "abc.def",
            "-----BEGIN RSA PRIVATE KEY-----\nMIIB\n-----END RSA PRIVATE KEY-----": "MIIB",
            "password = hunter2": "hunter2",
            '{"api_key": "s3cr3t"}': "s3cr3t",
            "SECRET: topvalue": "topvalue",
        }
        for text, leaked in cases.items():
            out = visualizer.redact(f"before {text} after")
            self.assertNotIn(leaked, out, text)
            self.assertIn("[REDACTED]", out)
            self.assertTrue(out.startswith("before") and out.endswith("after"), out)

    def test_plain_text_untouched(self):
        self.assertEqual(visualizer.redact("nothing to hide here"), "nothing to hide here")

    def test_state_text_is_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_ledger(root, [{"op": "start", "item": "a", "check": CHECK},
                                {"op": "pause", "item": "a", "reason": "token=abc123"}])
            self.assertNotIn("abc123", json.dumps(visualizer.build_state(root)))


class ServerTests(unittest.TestCase):
    def test_live_server_is_local_and_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_ledger(root, [{"op": "start", "item": "a", "check": CHECK}, PLAN])
            before = snapshot(root)
            server = visualizer.make_server(root, 0)
            self.assertEqual(server.server_address[0], "127.0.0.1")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 5)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            self.addCleanup(server.stopping.set)
            base = f"http://127.0.0.1:{server.server_address[1]}"

            with urllib.request.urlopen(base + "/api/state") as response:
                state = json.load(response)
            self.assertEqual(state["next"]["pending_approvals"], ["owner-review"])
            with urllib.request.urlopen(base + "/") as response:
                self.assertIn("text/html", response.headers["Content-Type"])
                self.assertNotIn("http://", response.read().decode().replace("http://127", ""))
            with urllib.request.urlopen(base + "/api/file?path=evolution.jsonl") as response:
                self.assertIn("plan", json.load(response)["content"])
            for path in ("/api/file?path=../x", "/api/file?path=/etc/passwd", "/nope"):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(base + path)
                self.assertEqual(caught.exception.code, 404)
            post = urllib.request.Request(base + "/api/state", data=b"x", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(post)
            self.assertEqual(caught.exception.code, 405)
            with urllib.request.urlopen(base + "/events") as stream:
                self.assertEqual(stream.readline().strip(), b"event: state")
                self.assertTrue(stream.readline().startswith(b"data: "))

            self.assertEqual(snapshot(root), before)


if __name__ == "__main__":
    unittest.main()
