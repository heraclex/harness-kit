import base64
import gzip
import hashlib
import json
import os
import re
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


T0 = 1_800_000_000_000
SECRETS = ("sekrit1", "sekrit2", "sekrit3", "sekrit4")


def write_jsonl(path: Path, records: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))


def write_program(root: Path) -> None:
    """E01 delivered, certified and archived; E02 started live with a paused item."""
    base = root / "_workspace"
    roadmap = {"program": "demo", "budget_seconds": 3600,
               "epics": [{"id": "E01", "title": "First", "mode": "auto"},
                         {"id": "E02", "title": "Second", "needs": ["E01"]}]}
    write_jsonl(base / "program/journal.jsonl", [
        {"id": "p1", "at_ms": T0, "kind": "freeze", "roadmap": roadmap},
        {"id": "p2", "at_ms": T0 + 50, "kind": "start", "epic": "E01", "branch": "e01"},
        {"id": "p3", "at_ms": T0 + 400, "kind": "review", "epic": "E01", "approved": False},
        {"id": "p4", "at_ms": T0 + 500, "kind": "review", "epic": "E01", "approved": True},
        {"id": "p5", "at_ms": T0 + 600, "kind": "spend", "epic": "E01", "role": "builder", "seconds": 30},
        {"id": "p6", "at_ms": T0 + 700, "kind": "certified", "epic": "E01", "revision": "f" * 40},
        {"id": "p7", "at_ms": T0 + 800, "kind": "archive", "epic": "E01", "active_seconds": 120,
         "first_pass_rate": 0.5},
        {"id": "p8", "at_ms": T0 + 900, "kind": "start", "epic": "E02", "branch": "e02"},
        {"id": "p9", "at_ms": T0 + 1000, "kind": "stop", "epic": "E02", "action": "needs-owner",
         "reason": "blocked on key=sekrit1"}])
    write_jsonl(base / "program/E01/state/evolution.jsonl", [
        dict(PLAN, items=["a"], gates=[], at_ms=T0 + 100),
        {"op": "preflight", "plan_sha256": "a" * 64, "at_ms": T0 + 110},
        {"op": "start", "item": "a", "role": "builder", "check": CHECK, "at_ms": T0 + 120},
        {"op": "finish", "item": "a", "check": CHECK, "exit": 0, "at_ms": T0 + 300,
         "evidence": "_workspace/audit/reports/a.json"}])
    (base / "program/E01/state/decisions.tsv").write_text(
        "id\tts\tphase\titem\tdecision\twhy\tevidence\tresult\tsupersedes\n"
        "1\t2027-01-15T08:00:00.200Z\tbuild\ta\tuse sqlite\tpassword: sekrit4\t\t\t\n")
    write_ledger(root, [dict(PLAN, items=["b"], gates=[], at_ms=T0 + 950),
                        {"op": "start", "item": "b", "check": CHECK, "at_ms": T0 + 960},
                        {"op": "pause", "item": "b", "reason": "token=sekrit2", "at_ms": T0 + 990}])
    write_jsonl(base / "traces/run1/lead-w.jsonl", [
        {"v": 1, "ts": T0 + 200, "event": "message", "from": "lead", "to": "builder", "kind": "delegate",
         "summary": "build a, password = sekrit3"},
        {"v": 1, "ts": T0 + 1100, "event": "human.needed", "from": "lead", "to": "owner",
         "kind": "permission", "source": "claude", "run_id": "run1"}])


def bundle_of(html: str) -> dict:
    packed = re.search(r'<script id="bundle" type="text/plain">([^<]*)</script>', html).group(1)
    return json.loads(gzip.decompress(base64.b64decode(packed)))


def frame_of(bundle: dict, number: int) -> dict:
    return dict(zip(bundle["keys"], (bundle["sections"][i] for i in bundle["index"][number])))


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


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        write_program(self.root)
        self.src = visualizer.Sources(self.root)

    def test_replay_follows_the_program_across_epic_scopes(self):
        self.assertEqual(self.src.scopes, ["live", "E01"])
        mid = visualizer.state_at(self.src, T0 + 450)
        self.assertEqual((mid["scope"], mid["events"], mid["program"]["current"]), ("E01", 4, "E01"))
        self.assertEqual({k: mid["program"]["epics"][0][k] for k in ("phase", "round", "reviews")},
                         {"phase": "start", "round": 2, "reviews": 1})
        self.assertEqual(len(mid["decisions"]), 1)
        self.assertIn("audit", [a["kind"] for a in mid["attention"]])
        certified = visualizer.state_at(self.src, T0 + 750)
        self.assertEqual(certified["scope"], "E01")
        self.assertNotIn("audit", [a["kind"] for a in certified["attention"]])

        live = visualizer.state_at(self.src)
        self.assertEqual((live["scope"], live["program"]["current"]), ("live", "E02"))
        first = live["program"]["epics"][0]
        self.assertEqual((first["phase"], first["reviews"], first["first_pass_rate"]), ("archive", 2, 0.5))
        self.assertEqual((live["program"]["spent_seconds"], live["program"]["remaining_seconds"]),
                         (150.0, 3450.0))
        self.assertEqual([a["kind"] for a in live["attention"]], ["paused", "program", "waiting"])
        self.assertEqual(visualizer.state_at(self.src, None, "E01")["events"], 4)
        for scope in ("E99", "../x"):
            with self.assertRaises(ValueError):
                visualizer.state_at(self.src, None, scope)
        text = json.dumps([mid, certified, live])
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def test_last_frame_is_live_and_the_bundle_rebuilds_every_frame(self):
        frames = self.src.frames()
        self.assertEqual((frames[0], frames[-1]), (T0, T0 + 1100))
        live, last = visualizer.state_at(self.src), visualizer.state_at(self.src, frames[-1])
        for key in set(live) - {"at", "now"}:
            self.assertEqual(last[key], live[key], key)
        bundle = visualizer.replay_bundle(self.src)
        self.assertEqual((bundle["frames"], len(bundle["index"])), (frames, len(frames)))
        self.assertLess(len(bundle["sections"]), len(frames) * len(bundle["keys"]))  # stored once
        for number, at in enumerate(frames):
            state = visualizer.state_at(self.src, at)
            state["team"] = {key: state["team"][key] for key in ("agents", "edges")}
            for key in visualizer.STATIC + ("timeline", "now"):
                del state[key]
            self.assertEqual(frame_of(bundle, number), state, at)
        self.assertEqual(bundle["static"], {key: live[key] for key in visualizer.STATIC})

    def test_export_is_offline_redacted_and_writes_outside_the_workspace(self):
        before = snapshot(self.root)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "replay.html"
            self.assertEqual(visualizer.export(self.root, out), out)
            html = out.read_text()
            self.assertIn(f'content="{visualizer.CSP}"', html)
            self.assertNotIn("https://", html)
            bundle = bundle_of(html)
            self.assertEqual(bundle["frames"], self.src.frames())
            for secret in SECRETS:
                self.assertNotIn(secret, html + json.dumps(bundle))
            with self.assertRaises(FileExistsError):
                visualizer.export(self.root, out)
            visualizer.export(self.root, out, force=True)
            self.assertEqual(os.listdir(tmp), ["replay.html"])
        for target in ("_workspace/replay.html", "_workspace/program/x.html"):
            with self.assertRaises(ValueError):
                visualizer.export(self.root, self.root / target)
        self.assertEqual(snapshot(self.root), before)

    def test_export_follows_no_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            victim, shared = Path(tmp) / "victim.txt", Path(tmp) / "shared"
            victim.write_text("victim")
            shared.mkdir()
            (shared / f".replay.html.{os.getpid()}.tmp").symlink_to(victim)
            out = visualizer.export(self.root, shared / "replay.html")
            self.assertEqual((victim.read_text(), out.is_symlink()), ("victim", False))
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            link = self.root / "_workspace/link.html"
            link.symlink_to(victim)
            with self.assertRaises(ValueError):
                visualizer.export(self.root, link, force=True)
            self.assertEqual((link.is_symlink(), victim.read_text()), (True, "victim"))
            link.unlink()

    def test_ledger_error_shows_only_from_its_own_moment(self):
        write_ledger(self.root, [dict(PLAN, items=["b"], gates=[], at_ms=T0 + 950),
                                 {"op": "start", "item": "b", "check": CHECK, "at_ms": T0 + 960},
                                 {"op": "finish", "item": "b", "check": CHECK, "exit": 0, "evidence": "",
                                  "at_ms": T0 + 1200}])
        src = visualizer.Sources(self.root)
        self.assertEqual(visualizer.state_at(src)["ledger_error"]["line"], 3)
        before = visualizer.state_at(src, T0 + 1100)
        self.assertIsNone(before["ledger_error"])
        self.assertNotIn("ledger_error", [a["kind"] for a in before["attention"]])
        errors = [frame_of(visualizer.replay_bundle(src), n)["ledger_error"] for n in (-2, -1)]
        self.assertEqual((errors[0], errors[1]["line"]), (None, 3))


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
            "sk-proj-" + "Q" * 24: "QQQQQQQQ",
            "xoxb-1234567890-abc": "1234567890",
            "glpat-" + "x" * 20: "xxxxxxxx",
            "AIza" + "S" * 35: "SSSSSSSS",
            "https://deploy:pa55w0rd@example.com/repo.git": "pa55w0rd",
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
    def serve(self, root: Path) -> str:
        server = visualizer.make_server(root, 0)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.stopping.set)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def status(self, request) -> int:
        try:
            with urllib.request.urlopen(request) as response:
                return response.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code

    def test_live_server_is_local_and_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_ledger(root, [{"op": "start", "item": "a", "check": CHECK}, PLAN])
            before = snapshot(root)
            base = self.serve(root)

            with urllib.request.urlopen(base + "/api/state") as response:
                state = json.load(response)
            self.assertEqual(state["next"]["pending_approvals"], ["owner-review"])
            with urllib.request.urlopen(base + "/") as response:
                self.assertIn("text/html", response.headers["Content-Type"])
                body = response.read().decode()
                self.assertNotIn("https://", body)  # no external resources
                self.assertNotIn("http://", body.replace("http://127", "").replace("http://www.w3.org/2000/svg", ""))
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

    def test_replay_api_and_rejected_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_program(root)
            base = self.serve(root)
            with urllib.request.urlopen(base + "/api/replay") as response:
                frames = json.load(response)["frames"]
            self.assertEqual(frames[-1], T0 + 1100)
            with urllib.request.urlopen(f"{base}/api/state?at={T0 + 450}&scope=E01") as response:
                state = json.load(response)
            self.assertEqual((state["at"], state["scope"], state["events"]), (T0 + 450, "E01", 4))
            for query in ("at=abc", "at=-5", "scope=E99", "scope=..%2Fx"):
                self.assertEqual(self.status(f"{base}/api/state?{query}"), 400, query)
            rebound = urllib.request.Request(base + "/api/state", headers={"Host": "evil.example"})
            self.assertEqual(self.status(rebound), 404)


if __name__ == "__main__":
    unittest.main()
