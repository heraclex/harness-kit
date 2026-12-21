import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "skills/harness/scripts/guardrails.py"


def proposed(before, changes):
    """Apply the advertised JSON Patch subset in memory, as an owner would."""
    for change in changes:
        assert change["op"] == "add"
        *parts, key = change["path"].strip("/").split("/")
        parent = before
        for name in parts:
            parent = parent[name]
        if key == "-":
            parent.append(change["value"])
        else:
            assert key not in parent
            parent[key] = change["value"]
    return before


class GuardrailTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="owner project ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def preview(self, runtime="both", *, ok=True):
        result = subprocess.run([sys.executable, SOURCE, "preview", runtime], cwd=self.root,
                                capture_output=True, text=True)
        if not ok:
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_decline_preserves_settings_and_proposal_is_additive(self):
        empty = self.preview()
        self.assertEqual(list(self.root.iterdir()), [])
        for name in empty:
            path = self.root / name
            path.parent.mkdir(parents=True)
            existing = {"hooks": {"other": [{"command": "private"}]}}
            if name.startswith(".claude"):
                existing["permissions"] = {"deny": ["Read(private)"], "ask": ["Edit"]}
            else:
                existing["version"] = 1
            path.write_text(json.dumps(existing))
        before = {name: (self.root / name).read_bytes() for name in empty}
        patch = self.preview()
        self.assertNotIn("private", json.dumps(patch))
        for name, data in before.items():
            path = self.root / name
            self.assertEqual(path.read_bytes(), data)
            after = proposed(json.loads(data), patch[name])
            self.assertEqual(after["hooks"]["other"], [{"command": "private"}])
            if name.startswith(".claude"):
                self.assertEqual(after["permissions"]["ask"], ["Edit"])
                for rule in ("Read(private)", "Read(**/.env)", "Bash(git push *)", "Bash(rm *)"):
                    self.assertIn(rule, after["permissions"]["deny"])
            path.write_text(json.dumps(after))
        self.assertEqual(self.preview(), {name: [] for name in empty})

    def test_invalid_or_linked_settings_refused_without_partial_preview(self):
        path = self.root / ".github/hooks/hooks.json"
        path.parent.mkdir(parents=True)
        for data in ("{", "[]", '{"version":true}', '{"hooks":{},"hooks":{}}',
                     '{"hooks":{"preToolUse":{}}}'):
            path.write_text(data)
            self.assertIn("cannot preview", self.preview(ok=False))
            self.assertEqual(path.read_text(), data)
        path.unlink()
        path.symlink_to(self.root / "missing")
        self.assertIn("symlink", self.preview(ok=False))

    @unittest.skipIf(os.name == "nt", "proposed commands target POSIX shells")
    def test_reviewed_commands_with_native_stdin_and_output(self):
        patch = self.preview()
        claude = proposed({}, patch[".claude/settings.json"])
        copilot = proposed({}, patch[".github/hooks/hooks.json"])
        (self.root / "scripts").mkdir()
        shutil.copyfile(SOURCE, self.root / "scripts/guardrails.py")
        (self.root / "alias").symlink_to(self.root / ".env")
        for runtime, handler in (
            ("claude", claude["hooks"]["PreToolUse"][0]["hooks"][0]),
            ("copilot", copilot["hooks"]["preToolUse"][0]),
        ):
            self.assertEqual(handler["type"], "command")

            def invoke(payload):
                # Only the fixed, freshly proposed handler runs; event commands are stdin data.
                proc = subprocess.run(handler["command"], shell=True, text=True, cwd=self.root,
                                      input=payload, capture_output=True,
                                      env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return json.loads(proc.stdout)

            def event(tool, args):
                if runtime == "claude":
                    return json.dumps({"tool_name": tool, "tool_input": args})
                return json.dumps({"toolName": tool.lower(), "toolArgs": args})

            for cmd in ("git status --short", "git diff --stat"):
                self.assertEqual(invoke(event("Bash", {"command": cmd})), {})
            key, tool = ("file_path", "Read") if runtime == "claude" else ("path", "view")
            self.assertEqual(invoke(event(tool, {key: "src/main.py"})), {})
            blocked = ["{", "null", event("Bash", {}), event("Bash", {"command": ["git"]}),
                       event("Grep", {"path": ".env"}), event("apply_patch", {"input": "diff"}),
                       event("PowerShell", {"command": "Remove-Item src"}),
                       event("Edit", {key: "scripts/guardrails.py"})]
            blocked += [event("Bash", {"command": cmd}) for cmd in (
                "git push origin HEAD:main", "git reset --hard", "rm -rf build", "cat .env",
                "git status --short\ntouch unexpected", "git diff --stat && git clean -fd")]
            blocked += [event(tool, {key: path}) for path in (
                ".env", "alias", "src/.env.local", "../other", "secrets/private", "key.pem")]
            if runtime == "copilot":
                blocked.append(event("bash", json.dumps({"command": "git push --force"})))
            for payload in blocked:
                with self.subTest(runtime=runtime, payload=payload):
                    out = invoke(payload)
                    if runtime == "claude":
                        out = out["hookSpecificOutput"]
                        self.assertEqual(out["hookEventName"], "PreToolUse")
                    self.assertEqual(out["permissionDecision"], "deny")
                    self.assertTrue(out["permissionDecisionReason"])
            self.assertFalse((self.root / "unexpected").exists())
