import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parent.parent / "scripts" / "install-vscode.py"
SPEC = importlib.util.spec_from_file_location("install_vscode", MODULE_PATH)
assert SPEC and SPEC.loader
install_vscode = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(install_vscode)


class InstallVscodeTests(unittest.TestCase):
    def test_parse_args_defaults_and_options(self):
        defaults = install_vscode.parse_args([])
        self.assertEqual(defaults.target, "project")
        self.assertEqual(defaults.root, "")
        self.assertFalse(defaults.dry_run)
        self.assertFalse(defaults.uninstall)

        parsed = install_vscode.parse_args(["--target", "user", "--dry-run", "--root", "/tmp/x"])
        self.assertEqual(parsed.target, "user")
        self.assertEqual(parsed.root, "/tmp/x")
        self.assertTrue(parsed.dry_run)

    def test_project_install_and_clean_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            user_agent = temp / ".github" / "agents" / "custom-user.agent.md"
            user_agent.parent.mkdir(parents=True, exist_ok=True)
            user_agent.write_text("keep me\n", encoding="utf-8")

            plan = install_vscode.build_install_plan("project", root=str(temp))
            dry = install_vscode.apply_install(plan, dry_run=True)
            self.assertTrue(dry["dry_run"])
            self.assertFalse(plan["state_path"].exists())

            res = install_vscode.apply_install(plan)
            self.assertFalse(res["dry_run"])
            self.assertTrue((temp / ".github" / "skills" / "harness" / "SKILL.md").exists())
            self.assertTrue((temp / ".github" / "skills" / "evolve" / "SKILL.md").exists())
            self.assertTrue((temp / ".github" / "agents" / "harness-architect.agent.md").exists())
            self.assertTrue((temp / ".github" / "prompts" / "harness.prompt.md").exists())
            self.assertTrue((temp / ".github" / "prompts" / "evolve.prompt.md").exists())
            self.assertTrue(plan["state_path"].exists())

            removed = install_vscode.apply_uninstall(plan)
            self.assertGreaterEqual(len(removed["removed"]), 5)
            self.assertFalse((temp / ".github" / "skills" / "harness").exists())
            self.assertFalse((temp / ".github" / "agents" / "harness-architect.agent.md").exists())
            self.assertFalse(plan["state_path"].exists())
            self.assertEqual(user_agent.read_text(encoding="utf-8"), "keep me\n")

    def test_user_install_omits_project_prompts(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            plan = install_vscode.build_install_plan("user", root=str(temp))
            install_vscode.apply_install(plan)
            self.assertTrue((temp / "skills" / "harness" / "SKILL.md").exists())
            self.assertTrue((temp / "agents" / "harness-architect.agent.md").exists())
            self.assertFalse((temp / "prompts").exists())

    def test_installed_evidence_loop_survives_a_project_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = install_vscode.build_install_plan("project", root=tmp)
            install_vscode.apply_install(plan)
            skill = root / ".github/skills/harness"
            self.assertTrue((skill / "references/evolution-loop.md").is_file())
            helper = root / "scripts/evolution.py"
            helper.parent.mkdir()
            helper.write_bytes((skill / "scripts/evolution.py").read_bytes())

            def run(*args):
                return json.loads(subprocess.check_output([sys.executable, helper, *args], cwd=root))

            check = (sys.executable, "-c", "from pathlib import Path; Path('output').read_text()")
            run("start", "M1-7", "--", *check)
            run("fail", "M1-7", "--gate", "qa", "--class", "missing-output", "--evidence", "qa-1")
            install_vscode.apply_uninstall(plan)
            self.assertEqual(run("status")["items"]["M1-7"]["action"], "fix")
            (root / "output").write_text("done", encoding="utf-8")
            self.assertEqual(run("finish", "M1-7", "--evidence", "qa-2", "--", *check)["action"], "done")

    def test_installed_evaluation_previews_without_provider_or_run_directory(self):
        for scope in ("project", "user"):
            with self.subTest(scope=scope), tempfile.TemporaryDirectory() as tmp:
                plan = install_vscode.build_install_plan(scope, root=tmp)
                install_vscode.apply_install(plan)
                skill = plan["base_dir"] / "skills/harness"
                self.assertTrue((skill / "references/evaluation-loop.md").is_file())
                preview = subprocess.check_output([
                    sys.executable, skill / "scripts/evaluation.py",
                    skill / "references/evaluation-example.json",
                    "--runtime", "copilot", "--model", "fixed-model",
                ], cwd=tmp)
                self.assertEqual(json.loads(preview)["max_calls"], 3)
                self.assertFalse((Path(tmp) / "_workspace").exists())


if __name__ == "__main__":
    unittest.main()
