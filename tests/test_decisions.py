import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/harness/scripts/decisions.py"
sys.path.insert(0, str(SCRIPT.parent))
import decisions  # noqa: E402


class DecisionsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.trail = self.root / "_workspace/decisions.tsv"

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, SCRIPT, *args], cwd=self.root, text=True, capture_output=True
        )

    def cli(self, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def refused(self, *args, error):
        result = self.run_cli(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(error, result.stderr)

    def add(self, item="A", why="because", *extra):
        return self.cli("add", "--phase", "build", "--item", item, "--decision", "go",
                        "--why", why, *extra)

    def test_ids_sequential_across_processes_and_header_once(self):
        self.assertEqual(self.add()["id"], "1")
        self.assertEqual(self.cli("session", "--note", "handoff")["id"], "2")
        self.assertEqual(self.add()["id"], "3")
        lines = self.trail.read_text().splitlines()
        self.assertEqual(lines[0], decisions.HEADER)
        self.assertEqual(sum(line == decisions.HEADER for line in lines), 1)
        self.assertRegex(json.loads(self.run_cli("list", "--json").stdout)[0]["ts"],
                         r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        marker = decisions.read_rows(self.trail)[1]
        self.assertEqual((marker["phase"], marker["decision"], marker["item"], marker["why"]),
                         ("session", "start", "-", "handoff"))

    def test_supersedes_must_exist(self):
        self.add()
        self.refused("add", "--phase", "p", "--item", "A", "--decision", "d", "--why", "w",
                     "--supersedes", "9", error="no such id")
        self.assertEqual(len(decisions.read_rows(self.trail)), 1)
        self.assertEqual(self.add("A", "fix", "--supersedes", "1")["supersedes"], "1")

    def test_explicit_blank_or_non_integer_supersedes_refused(self):
        self.add()
        for value in ("", " ", "abc", "1.0"):
            self.refused("add", "--phase", "p", "--item", "A", "--decision", "d", "--why", "w",
                         "--supersedes", value, error="no such id")
        self.assertEqual(len(decisions.read_rows(self.trail)), 1)
        self.assertEqual(self.add()["supersedes"], "")

    def test_list_item_filter_matches_sanitized_identifier(self):
        self.add("@A")
        self.add("B")
        listed = json.loads(self.run_cli("list", "--item", "@A", "--json").stdout)
        self.assertEqual([row["item"] for row in listed], ["'@A"])

    @unittest.skipUnless(decisions.fcntl, "fcntl unavailable")
    def test_concurrent_appends_get_unique_sequential_ids(self):
        procs = [
            subprocess.Popen(
                [sys.executable, "-c",
                 "import sys; sys.path.insert(0, sys.argv[1]); import decisions\n"
                 "for n in range(10): decisions.append_row(decisions.TRAIL, "
                 "{'phase': 'p', 'item': sys.argv[2], 'decision': 'd', 'why': str(n)})",
                 str(SCRIPT.parent), f"W{worker}"],
                cwd=self.root, stderr=subprocess.PIPE, text=True)
            for worker in range(4)
        ]
        for proc in procs:
            error = proc.stderr.read()
            proc.stderr.close()
            self.assertEqual(proc.wait(), 0, error)
        rows = decisions.read_rows(self.trail)
        self.assertEqual([row["id"] for row in rows], [str(n) for n in range(1, 41)])

    def test_blank_required_value_refused(self):
        self.refused("add", "--phase", "p", "--item", " ", "--decision", "d", "--why", "w",
                     error="must not be blank")

    def test_sanitization(self):
        row = self.add("A", "line1\nline2\tcol\r", "--evidence", "=SUM(A1)", "--result", "-1")
        self.assertEqual(row["why"], "line1 line2 col ")
        self.assertEqual(row["evidence"], "'=SUM(A1)")
        self.assertEqual(row["result"], "'-1")
        self.assertEqual(len(decisions.read_rows(self.trail)), 1)
        self.assertEqual(decisions.sanitize("@x"), "'@x")
        self.assertEqual(decisions.sanitize("+x"), "'+x")

    def test_truncated_last_line_ignored_and_append_refused(self):
        self.add()
        with open(self.trail, "a") as handle:
            handle.write("2\t2026-01-01T00:00:00Z\tbu")
        self.assertEqual(len(decisions.read_rows(self.trail)), 1)
        listed = json.loads(self.run_cli("list", "--json").stdout)
        self.assertEqual([row["id"] for row in listed], ["1"])
        self.refused("add", "--phase", "p", "--item", "A", "--decision", "d", "--why", "w",
                     error="truncated")

    def test_malformed_row_and_wrong_header(self):
        self.assertEqual(decisions.read_rows(self.root / "missing.tsv"), [])
        self.add()
        with open(self.trail, "a") as handle:
            handle.write("2\tonly\tthree\n")
        with self.assertRaisesRegex(ValueError, "line 3"):
            decisions.read_rows(self.trail)
        bad = self.root / "bad.tsv"
        bad.write_text("id\tts\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "line 1"):
            decisions.read_rows(bad)
        self.trail.write_text("id\tts\n", encoding="utf-8")
        self.refused("add", "--phase", "p", "--item", "A", "--decision", "d", "--why", "w",
                     error="header")
        self.assertEqual(self.trail.read_text(), "id\tts\n")

    def test_list_filters_by_item_and_never_writes(self):
        self.add("A")
        self.add("B")
        before = self.trail.read_bytes()
        listed = json.loads(self.run_cli("list", "--item", "B", "--json").stdout)
        self.assertEqual([row["item"] for row in listed], ["B"])
        text = self.run_cli("list", "--item", "A").stdout
        self.assertIn("A", text.splitlines()[1])
        self.assertEqual(len(text.splitlines()), 2)
        self.assertEqual(self.trail.read_bytes(), before)

    def test_list_without_file_does_not_create_it(self):
        self.assertEqual(self.run_cli("list", "--json").returncode, 0)
        self.assertFalse(self.trail.exists())

    def test_existing_bytes_unchanged_by_append(self):
        self.add("A")
        before = self.trail.read_bytes()
        self.add("B")
        after = self.trail.read_bytes()
        self.assertTrue(after.startswith(before))
        self.assertGreater(len(after), len(before))


if __name__ == "__main__":
    unittest.main()
