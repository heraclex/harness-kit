#!/usr/bin/env python3
"""Install harness-kit skills, agent, and prompts for VS Code GitHub Copilot."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ".harness-kit-vscode-state.json"
VERSION = "0.0.10"


def resolve_base_dir(target: str, root: str = "", cwd: Path | None = None, home: Path | None = None) -> Path:
    cwd_path = (cwd or Path.cwd()).resolve()
    home_path = home or Path.home()
    if target == "user":
        return Path(root).resolve() if root else home_path / ".copilot"
    if target == "project":
        project_root = Path(root).resolve() if root else cwd_path
        return project_root / ".github"
    raise ValueError(f"Invalid target: {target} (expected project or user)")


def build_install_plan(
    target: str,
    root: str = "",
    cwd: Path | None = None,
    home: Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict:
    base_dir = resolve_base_dir(target, root=root, cwd=cwd, home=home)
    copies = [
        {"src": repo_root / "skills" / "harness", "dst": base_dir / "skills" / "harness", "kind": "dir"},
        {"src": repo_root / "skills" / "evolve", "dst": base_dir / "skills" / "evolve", "kind": "dir"},
    ]

    agent_dir = repo_root / "adapters" / "vscode-copilot" / "agents"
    for agent_file in sorted(agent_dir.iterdir(), key=lambda p: p.name):
        if agent_file.is_file():
            copies.append({"src": agent_file, "dst": base_dir / "agents" / agent_file.name, "kind": "file"})

    if target == "project":
        prompt_dir = repo_root / "adapters" / "vscode-copilot" / "prompts"
        for prompt_file in sorted(prompt_dir.iterdir(), key=lambda p: p.name):
            if prompt_file.is_file():
                copies.append({"src": prompt_file, "dst": base_dir / "prompts" / prompt_file.name, "kind": "file"})

    return {
        "base_dir": base_dir,
        "state_path": base_dir / STATE_FILE,
        "copies": copies,
    }


def apply_install(plan: dict, dry_run: bool = False) -> dict:
    for item in plan["copies"]:
        if not item["src"].exists():
            raise FileNotFoundError(f"Missing source asset: {item['src']}")

    if dry_run:
        return {"dry_run": True, "installed": [str(item["dst"]) for item in plan["copies"]]}

    installed: list[str] = []
    for item in plan["copies"]:
        dst: Path = item["dst"]
        src: Path = item["src"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        if item["kind"] == "dir":
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        installed.append(str(dst))

    plan["state_path"].write_text(
        json.dumps({"version": VERSION, "installed": installed}, indent=2) + "\n",
        encoding="utf-8",
    )
    return {"dry_run": False, "installed": installed}


def apply_uninstall(plan: dict, dry_run: bool = False) -> dict:
    state_path: Path = plan["state_path"]
    if not state_path.exists():
        return {"dry_run": dry_run, "removed": []}

    state = json.loads(state_path.read_text(encoding="utf-8"))
    paths = state.get("installed", [])
    if not isinstance(paths, list):
        paths = []

    if dry_run:
        return {"dry_run": True, "removed": list(paths)}

    removed: list[str] = []
    for raw in paths:
        target = Path(raw)
        if target.is_dir():
            shutil.rmtree(target)
            removed.append(str(target))
        elif target.exists():
            target.unlink()
            removed.append(str(target))

    state_path.unlink(missing_ok=True)
    return {"dry_run": False, "removed": removed}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Install harness-kit skills, agent, and prompts for VS Code GitHub Copilot."
    )
    parser.add_argument(
        "--target",
        choices=["project", "user"],
        default="project",
        help="Install into ./.github (project) or ~/.copilot (user). Default: project",
    )
    parser.add_argument("--root", default="", help="Override target root directory")
    parser.add_argument("--dry-run", action="store_true", help="Preview operations without writing")
    parser.add_argument("--uninstall", action="store_true", help="Remove files installed by this script")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    plan = build_install_plan(args.target, root=args.root)
    if args.uninstall:
        res = apply_uninstall(plan, dry_run=args.dry_run)
        prefix = "[dry-run] Would remove" if args.dry_run else "Removed"
        print(f"{prefix} {len(res['removed'])} item(s) from {plan['base_dir']}")
        for path in res["removed"]:
            print(f"  - {path}")
        return 0

    res = apply_install(plan, dry_run=args.dry_run)
    prefix = "[dry-run] Would install" if args.dry_run else "Installed"
    print(f"{prefix} {len(res['installed'])} item(s) into {plan['base_dir']}")
    for path in res["installed"]:
        print(f"  - {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
