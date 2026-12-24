import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "skills/harness/scripts"
sys.path.insert(0, str(SCRIPTS))

import traces  # noqa: E402

TRACES = SCRIPTS / "traces.py"
# Trimmed from payloads captured with Claude Code 2.1.332 and Copilot CLI 1.0.129.
CLAUDE = {"session_id": "8bebce4a-8fbe-4a19-9c21-a7d2e8dce119", "cwd": "/private/tmp/hookprobe",
          "prompt_id": "31adc837", "permission_mode": "bypassPermissions"}
COPILOT = {"session_id": "cc95bf1c-7edb-49f7-9811-ca1d64dc50e6", "cwd": "/private/tmp/hookprobe",
           "timestamp": "2026-12-24T09:07:56.697Z"}


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None
            for p in sorted(root.rglob("*"))}


class Workspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "_workspace").mkdir()

    def write(self, rel: str, records: list, raw: bytes = b"") -> Path:
        path = self.root / "_workspace" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in records) + raw)
        return path


class WriterTests(Workspace):
    def test_nothing_is_written_without_a_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(traces.append(Path(tmp), "run", "lead", "w", traces.record("message", "lead")))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_concurrent_writers_lose_no_lines(self):
        script = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport traces\nfrom pathlib import Path\n"
                  "for n in range(200):\n"
                  "    traces.append(Path(sys.argv[2]), 'run', 'lead', 'same',"
                  " traces.record('message', 'lead', summary=sys.argv[3] + str(n) + 'x' * 2000))\n")
        workers = [subprocess.Popen([sys.executable, "-B", "-c", script, str(SCRIPTS), str(self.root), f"w{i}-"])
                   for i in range(4)]
        for worker in workers:
            self.assertEqual(worker.wait(timeout=60), 0)
        shard = traces.shard_path(self.root, "run", "lead", "same")
        records = lines(shard)  # every line parses: no interleaved writes
        self.assertEqual(len(records), 800)
        self.assertEqual(len({r["summary"] for r in records}), 800)
        self.assertEqual(shard.stat().st_mode & 0o777, 0o600)

    def test_oversized_lines_are_clipped_or_dropped(self):
        long = traces.record("message", "lead", summary="y" * 20000)
        path = traces.append(self.root, "run", "lead", "w", long)
        self.assertEqual(len(lines(path)[0]["summary"]), 120)
        huge = traces.record("message", "lead", kind="z" * 20000)
        self.assertIsNone(traces.append(self.root, "run", "lead", "w", huge))
        self.assertEqual(len(lines(path)), 1)

    def test_names_cannot_escape_the_trace_folder(self):
        path = traces.append(self.root, "../../etc", "../x", "a/b", traces.record("message", "lead"))
        self.assertTrue(path.resolve().is_relative_to(self.root / "_workspace/traces"))


class HookTests(Workspace):
    def capture(self, payload, **env) -> dict | None:
        return traces.from_hook(payload, env, self.root)

    def test_claude_session_delegation_and_subagent(self):
        start = self.capture(dict(CLAUDE, hook_event_name="SessionStart", source="startup"))
        self.assertEqual((start["event"], start["from"], start["to"], start["kind"]),
                         ("agent.start", "lead", "owner", "startup"))
        self.assertEqual(traces.source_of(CLAUDE, {}), "claude")
        delegate = self.capture(dict(CLAUDE, hook_event_name="PreToolUse", tool_name="Agent",
                                     tool_input={"description": "Read README second line",
                                                 "prompt": "Read the file", "subagent_type": "Explore"}),
                                HARNESS_ROLE="Implementer")
        self.assertEqual((delegate["event"], delegate["from"], delegate["to"], delegate["kind"],
                          delegate["summary"]),
                         ("message", "implementer", "explore", "delegate", "Read README second line"))
        sub = self.capture(dict(CLAUDE, hook_event_name="SubagentStart", agent_id="a03af",
                                agent_type="Explore"))
        self.assertEqual((sub["event"], sub["from"], sub["to"], sub["agent_id"]),
                         ("agent.start", "explore", "lead", "a03af"))

    def test_copilot_timestamps_subagent_stop_and_tools(self):
        self.assertEqual(traces.source_of(COPILOT, {}), "copilot")
        stop = self.capture(dict(COPILOT, hook_event_name="SubagentStop", agent_type="explore",
                                 last_assistant_message="first line of readme", stop_reason="end_turn"))
        self.assertEqual((stop["event"], stop["from"], stop["to"], stop["kind"], stop["summary"]),
                         ("agent.stop", "explore", "lead", "end_turn", "first line of readme"))
        self.assertEqual(stop["ts"], traces.parse_ts("2026-12-24T09:07:56.697Z"))
        delegate = self.capture(dict(COPILOT, hook_event_name="PreToolUse", tool_name="Agent",
                                     tool_input={"description": "d", "agent_type": "explore",
                                                 "name": "readme-second-line"}))
        self.assertEqual(delegate["to"], "explore")
        self.assertIsNone(self.capture(dict(COPILOT, hook_event_name="PostToolUse", tool_name="Agent")))
        written = self.capture(dict(COPILOT, hook_event_name="PostToolUse", tool_name="create",
                                    tool_input={"path": str(self.root / "src/app.py")}))
        self.assertEqual((written["event"], written["artifact"]), ("artifact.written", "src/app.py"))
        shell = self.capture(dict(COPILOT, hook_event_name="PostToolUse", tool_name="bash",
                                  tool_input=json.dumps({"command": "make test"}),
                                  tool_result={"result_type": "success"}))
        self.assertEqual((shell["event"], shell["kind"], shell["summary"], shell["outcome"]),
                         ("tool.call", "bash", "make test", "success"))

    def test_skipped_payloads(self):
        self.assertIsNone(self.capture(dict(CLAUDE, hook_event_name="UserPromptSubmit",
                                            prompt="  <task-notification>done</task-notification>")))
        self.assertIsNone(self.capture(dict(CLAUDE, hook_event_name="PreToolUse", tool_name="Bash")))
        self.assertIsNone(self.capture(dict(COPILOT, hook_event_name="Stop", stop_reason="end_turn")))
        self.assertIsNone(self.capture({}))

    def test_hook_writes_one_attributed_redacted_shard_line(self):
        payload = dict(CLAUDE, cwd=str(self.root), hook_event_name="UserPromptSubmit",
                       prompt="deploy with token=abc123 now")
        env = {"HARNESS_RUN_ID": "runner-1", "HARNESS_ROLE": "Implementer", "HARNESS_ITEM": "A",
               "HARNESS_DISPATCH": "d3", "HARNESS_PARENT": "runner"}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(traces.hook(io.StringIO(json.dumps(payload)), env), 0)
        self.assertEqual(out.getvalue(), "")
        shard = self.root / "_workspace/traces/runner-1/implementer-8bebce4a-8fb.jsonl"
        [rec] = lines(shard)
        self.assertEqual((rec["event"], rec["from"], rec["to"], rec["item"], rec["dispatch"], rec["source"]),
                         ("message", "runner", "implementer", "A", "d3", "claude"))
        self.assertNotIn("abc123", shard.read_text())

    def test_hook_never_fails_or_prints(self):
        with tempfile.TemporaryDirectory() as bare:
            for stdin in ("", "not json", "[1, 2]", json.dumps(dict(CLAUDE, cwd=bare,
                                                                     hook_event_name="SessionStart"))):
                result = subprocess.run([sys.executable, "-B", TRACES, "hook"], input=stdin, cwd=bare,
                                        capture_output=True, text=True, env=dict(os.environ, CLAUDE_PROJECT_DIR=""))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""), stdin)
            self.assertEqual(list(Path(bare).iterdir()), [])
        with mock.patch.object(traces, "from_hook", side_effect=RuntimeError("boom")):
            self.assertEqual(traces.hook(io.StringIO(json.dumps(dict(CLAUDE, cwd=str(self.root)))), {}), 0)


class ConfigTests(unittest.TestCase):
    def test_merge_is_idempotent_and_keeps_other_settings(self):
        mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./guard.sh"}]}
        settings = {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"PreToolUse": [mine]}}
        merged, added = traces.merge_hooks(settings)
        self.assertEqual(added, list(traces.HOOK_EVENTS))
        self.assertEqual(merged["permissions"], settings["permissions"])
        self.assertEqual(merged["hooks"]["PreToolUse"][0], mine)
        self.assertEqual(len(merged["hooks"]["PreToolUse"]), 2)
        again, added = traces.merge_hooks(merged)
        self.assertEqual((again, added), (merged, []))
        self.assertEqual(settings["hooks"]["PreToolUse"], [mine])  # input left alone
        for bad in ({"hooks": []}, {"hooks": {"Stop": {}}}):
            with self.assertRaises(ValueError):
                traces.merge_hooks(bad)

    def test_write_hooks_only_writes_when_something_is_added(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".claude/settings.local.json"
            self.assertEqual(traces.write_hooks(path)["added"], list(traces.HOOK_EVENTS))
            before = path.stat().st_mtime_ns
            self.assertEqual(traces.write_hooks(path)["added"], [])
            self.assertEqual(path.stat().st_mtime_ns, before)
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["settings.local.json"])


class ReaderTests(Workspace):
    def test_parse_ts(self):
        cases = {1798103300325: 1798103300325, 12.9: 12, "2026-01-01T00:00:00Z": 1767225600000,
                 "2026-01-01T00:00:00": 1767225600000, "2026-01-01T01:00:00+01:00": 1767225600000}
        for value, expected in cases.items():
            self.assertEqual(traces.parse_ts(value), expected, value)
        for value in (True, float("inf"), float("nan"), -1, 1e15, "", "  ", "soon", None, [1]):
            self.assertIsNone(traces.parse_ts(value), value)

    def test_corrupt_lines_are_faults_and_a_write_in_progress_is_ignored(self):
        path = self.write("traces/r/a-w.jsonl", [{"event": "message", "from": "a", "extra": {"k": 1}}],
                          raw=b'{"event": nope}\n[1]\n{"event": "message", "from": "b"}\n{"event": "mess')
        records, faults = traces.read_jsonl(path, "s")
        self.assertEqual([(r["from"], r["n"]) for r in records], [("a", 1), ("b", 4)])
        self.assertEqual(records[0]["extra"], {"k": 1})  # unknown fields are kept
        self.assertEqual([f["line"] for f in faults], [2, 3])

    def test_large_files_are_read_from_the_tail(self):
        path = self.write("traces/r/a-w.jsonl", [{"event": "message", "from": f"a{n}"} for n in range(50)])
        with mock.patch.object(traces, "READ_LIMIT", 200):
            records, faults = traces.read_jsonl(path, "s")
        self.assertEqual(records[-1]["from"], "a49")
        self.assertLess(len(records), 50)
        self.assertEqual([f["line"] for f in faults], [0])
        self.assertIn("older lines skipped", faults[0]["message"])

    def test_settle_keeps_each_source_monotonic(self):
        events = traces.settle([{"ts": None}, {"ts": 200}, {"ts": 100}, {"ts": None}, {"ts": 300}])
        self.assertEqual([e["t"] for e in events], [200, 200, 200, 200, 300])
        self.assertEqual([e["t"] for e in traces.settle([{"ts": None}])], [0])

    def test_symlinked_shards_are_not_read(self):
        outside = self.root / "outside.jsonl"
        outside.write_text(json.dumps({"event": "message", "from": "intruder"}) + "\n")
        self.write("traces/r/a-w.jsonl", [{"event": "message", "from": "lead", "ts": 5}])
        (self.root / "_workspace/traces/r/b-w.jsonl").symlink_to(outside)
        (self.root / "_workspace/traces/link").symlink_to(self.root / "_workspace/traces/r")
        events, faults = traces.read_shards(self.root / "_workspace")
        self.assertEqual([e["from"] for e in events], ["lead"])
        self.assertEqual(faults, [])


class AdapterTests(Workspace):
    def test_collect_merges_program_runner_ledger_and_shards(self):
        self.write("program/journal.jsonl", [
            {"id": "p1", "at_ms": 1000, "kind": "freeze", "roadmap": {"program": "demo"}},
            {"id": "p2", "at_ms": 2000, "kind": "start", "epic": "E01", "branch": "e01"},
            {"id": "p3", "at_ms": 3000, "kind": "dispatch", "epic": "E01", "role": "reviewer"},
            {"id": "p4", "at_ms": 4000, "kind": "review", "epic": "E01", "approved": False,
             "summary": "missing tests"},
            {"id": "p5", "at_ms": 5000, "kind": "spend", "epic": "E01", "role": "reviewer",
             "seconds": 1.5, "outcome": "ok", "exit": 0},
            {"id": "p6", "at_ms": 5500, "kind": "fix", "epic": "E01", "round": 1,
             "fixed": "0123456789abcdef", "summary": "added the missing tests", "problem": None},
            {"id": "p7", "at_ms": 9000, "kind": "stop", "epic": "E01", "action": "needs-owner",
             "reason": "password = hunter2"}])
        self.write("program/E01/state/runner/journal.jsonl", [
            {"at_ms": 2500, "kind": "wake", "session": "runner-7"},
            {"at_ms": 2600, "kind": "dispatch", "id": "d1", "item": "T1", "role": "implementer"},
            {"at_ms": 2700, "kind": "fail", "item": "T1", "gate": "check", "role": "implementer",
             "category": "test-failure", "detail": "1 failed"},
            {"at_ms": 2800, "kind": "worker-end", "dispatch": "d1", "item": "T1", "outcome": "timeout",
             "exit": 1}])
        self.write("program/E01/state/evolution.jsonl", [{"op": "start", "item": "ignored"}])
        self.write("evolution.jsonl", [{"op": "session-start", "session": "s1", "at_ms": 6000},
                                       {"op": "start", "item": "T2", "role": "builder", "at_ms": 6100},
                                       {"op": "fail", "item": "T2", "gate": "check", "category": "c",
                                        "at_ms": 6200},
                                       {"op": "finish", "item": "T2", "exit": 0, "at_ms": 6300}])
        self.write("traces/runner-7/implementer-abc.jsonl",
                   [{"v": 1, "ts": 2650, "event": "tool.call", "from": "implementer", "kind": "bash",
                     "note": "token=abc123"}], raw=b"garbage\n")

        data = traces.collect(self.root)
        events = data["events"]
        self.assertEqual([e["t"] for e in events], sorted(e["t"] for e in events))
        by = {(e["src"], e["n"]): e for e in events}
        self.assertEqual(by[("program/journal.jsonl", 7)]["event"], "human.needed")
        self.assertEqual(by[("program/journal.jsonl", 5)]["round"], 2)  # after the rejected review
        fix = by[("program/journal.jsonl", 6)]
        self.assertEqual((fix["event"], fix["from"], fix["kind"], fix["round"], fix["summary"]),
                         ("artifact.written", "fixer", "fixed", 2,
                          "committed 0123456789ab: added the missing tests"))
        self.assertEqual(by[("program/E01/state/runner/journal.jsonl", 4)]["from"], "implementer")
        self.assertEqual(by[("program/E01/state/runner/journal.jsonl", 4)]["round"], 2)
        self.assertEqual(by[("program/E01/state/runner/journal.jsonl", 1)]["run_id"], "runner-7")
        self.assertNotIn(("program/E01/state/evolution.jsonl", 1), by)  # the runner journal wins
        self.assertEqual([(e["event"], e["round"]) for e in events if e["src"] == "evolution.jsonl"],
                         [("agent.start", None), ("agent.start", 1), ("gate.result", 1),
                          ("gate.result", 2)])
        self.assertEqual(data["faults"], [{"src": "traces/runner-7/implementer-abc.jsonl", "line": 2,
                                           "message": data["faults"][0]["message"]}])
        text = json.dumps(data["events"])
        self.assertNotIn("hunter2", text)
        self.assertNotIn("abc123", text)
        self.assertEqual(len(data["program"]), 7)

    def test_team_spans_edges_and_statuses(self):
        def event(t, name, actor, to=None, **extra):
            return {"t": t, "event": name, "from": actor, "to": to, **extra}

        result = traces.team([
            event(1, "agent.start", "lead", "owner"),
            event(2, "message", "lead", "qa", kind="delegate"),
            event(3, "agent.start", "qa", "lead"),  # the hook start for the same span
            event(4, "agent.start", "builder", "runner", item="A"),
            event(5, "agent.start", "builder", "runner", item="A"),  # journal echo of the start
            event(6, "gate.result", "check", "builder", kind="failed"),
            event(7, "agent.stop", "builder", "runner", kind="timeout"),
            event(8, "human.needed", "lead", "owner", kind="permission"),
            event(9, "agent.stop", "qa", "lead", kind="end_turn")])
        agents = {a["name"]: a for a in result["agents"]}
        self.assertEqual({name: a["status"] for name, a in agents.items()},
                         {"lead": "waiting", "owner": "seen", "qa": "done", "builder": "failed",
                          "runner": "seen", "check": "seen"})
        self.assertEqual(agents["qa"]["parent"], "lead")
        self.assertEqual([(s["agent"], s["start"], s["end"], s["status"]) for s in result["spans"]],
                         [("lead", 1, None, "active"), ("qa", 2, 9, "done"), ("builder", 4, 7, "failed")])
        edges = {(e["from"], e["to"]): (e["kind"], e["count"]) for e in result["edges"]}
        self.assertEqual(edges[("lead", "qa")], ("delegate", 1))
        self.assertEqual(edges[("runner", "builder")], ("dispatch", 1))
        self.assertEqual(edges[("check", "builder")], ("gate", 1))
        self.assertEqual(edges[("lead", "owner")], ("human", 1))
        self.assertEqual([p["t"] for p in result["points"]], [6, 8])


class CommandTests(Workspace):
    def run_cli(self, *args, cwd=None):
        return subprocess.run([sys.executable, "-B", TRACES, *args], cwd=cwd or self.root,
                              capture_output=True, text=True, env=dict(os.environ, HARNESS_RUN_ID="r1"))

    def test_emit_and_list(self):
        result = self.run_cli("emit", "--event", "gate.result", "--from", "QA Lead", "--to", "builder",
                              "--item", "A", "--kind", "failed", "--summary", "key: s3cr3t", "--round", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        written = Path(json.loads(result.stdout)["written"])
        self.assertEqual(written.parent, self.root / "_workspace/traces/r1")
        [rec] = lines(written)
        self.assertEqual((rec["from"], rec["to"], rec["round"], rec["source"]), ("qa lead", "builder", 2, "emit"))
        self.assertNotIn("s3cr3t", written.read_text())
        before = snapshot(self.root)
        listed = self.run_cli("list", "--json")
        self.assertEqual(json.loads(listed.stdout)["events"][0]["kind"], "failed")
        self.assertIn("gate.result", self.run_cli("list").stdout)
        self.assertEqual(snapshot(self.root), before)
        with tempfile.TemporaryDirectory() as bare:
            result = self.run_cli("emit", "--event", "message", "--from", "lead", cwd=bare)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(list(Path(bare).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
