#!/usr/bin/env python3
"""Preview project guardrails or evaluate one pre-tool event. Never install settings."""

import argparse
import json
import sys
from pathlib import Path

SETTINGS = {"claude": Path(".claude/settings.json"), "copilot": Path(".github/hooks/hooks.json")}
COMMANDS = ("git status", "git status --short", "git diff --stat", "git diff --cached --stat")
DENY = [
    "Read(**/.env)", "Read(**/.env.*)", "Read(**/*.pem)", "Read(**/secrets/**)",
    "Bash(rm *)", "Bash(git reset --hard *)", "Bash(git clean *)",
    "Bash(git push *)", "Bash(git switch main)", "Bash(git checkout main)",
]


def unique(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def additions(settings: dict, runtime: str) -> list[dict]:
    """JSON Patch against the current file (or {}), without echoing existing values."""
    patch = []

    def add(path: str, value) -> None:
        patch.append({"op": "add", "path": path, "value": value})

    def extend(section: str, key: str, entries: list, kind: type) -> None:
        parent = settings.get(section, {})
        if not isinstance(parent, dict):
            raise ValueError(f"expected object at /{section}")
        current = parent.get(key, [])
        if not isinstance(current, list) or not all(isinstance(x, kind) for x in current):
            raise ValueError(f"unexpected entries at /{section}/{key}")
        if section not in settings:
            add(f"/{section}", {})
        if key not in parent:
            add(f"/{section}/{key}", [])
        for entry in entries:
            if entry not in current:
                add(f"/{section}/{key}/-", entry)

    if runtime == "claude":
        extend("permissions", "deny", DENY, str)
        command = 'python3 -I "${CLAUDE_PROJECT_DIR:-.}/scripts/guardrails.py" check claude'
        handler = {"type": "command", "command": command, "timeout": 10}
        extend("hooks", "PreToolUse", [{"hooks": [handler]}], dict)
    else:
        if "version" not in settings:
            add("/version", 1)
        elif type(settings["version"]) is not int or settings["version"] != 1:
            raise ValueError("expected Copilot hooks version 1")
        handler = {"type": "command", "command": "python3 -I scripts/guardrails.py check copilot",
                   "timeoutSec": 10}
        extend("hooks", "preToolUse", [handler], dict)
    return patch


def preview(runtime: str) -> list[dict]:
    path = SETTINGS[runtime]
    for component in (*reversed(path.parents), path):
        if component.is_symlink():
            raise ValueError(f"{path}: symlink in settings path")
    if not path.exists():
        return additions({}, runtime)
    if not path.is_file():
        raise ValueError(f"{path}: expected a regular file")
    settings = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(settings, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return additions(settings, runtime)


def protected(path: str, cwd: str) -> bool:
    root = Path(__file__).resolve().parents[1]  # owner-reviewed project copy in scripts/
    target = root / cwd / path
    for candidate in (target, target.resolve()):
        if not candidate.is_relative_to(root):
            return True
        parts = candidate.relative_to(root).as_posix().lower().split("/")
        if any(p in ("..", ".git", ".ssh", ".claude", "secrets", "guardrails.py")
               or p == ".env" or p.startswith(".env.") or p.endswith((".pem", ".key"))
               for p in parts):
            return True
        if parts[:2] == [".github", "hooks"]:
            return True
    return False


def denial(event: dict, runtime: str) -> str:
    if not isinstance(event, dict):
        raise ValueError("invalid event")
    if runtime == "claude":
        name, args = event.get("tool_name"), event.get("tool_input")
    else:
        name, args = event.get("toolName"), event.get("toolArgs")
        if isinstance(args, str):
            args = json.loads(args, object_pairs_hook=unique)
    if not isinstance(name, str) or not name.strip() or not isinstance(args, dict):
        raise ValueError("invalid tool request")
    name = name.strip().lower()
    if name in ("bash", "powershell", "shell", "run_in_terminal", "terminal") or "command" in args:
        if args.get("command") not in COMMANDS:
            return "Shell command outside the reviewed list"
    if name == "apply_patch":
        return "Use a single-file edit with a reviewable target"
    if (name in ("read", "write", "edit", "multiedit", "notebookedit", "view", "create",
                 "str_replace_editor") or name in ("grep", "glob", "rg") and "path" in args):
        paths = [args[k] for k in ("file_path", "path", "notebook_path") if k in args]
        cwd = event.get("cwd", ".")
        if len(paths) != 1 or not isinstance(paths[0], str) or not paths[0].strip() or not isinstance(cwd, str):
            raise ValueError("invalid file request")
        if protected(paths[0], cwd):
            return "Protected or out-of-project file"
    return ""


def check(runtime: str) -> dict:
    try:
        event = json.load(sys.stdin, object_pairs_hook=unique)
        reason = denial(event, runtime)
    except (ValueError, OSError, RuntimeError):
        reason = "Cannot verify tool request"
    if not reason:
        return {}  # defer to normal permissions; never grant access
    result = {"permissionDecision": "deny", "permissionDecisionReason": reason}
    if runtime == "claude":
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", **result}}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("preview").add_argument("runtime", choices=[*SETTINGS, "both"])
    commands.add_parser("check").add_argument("runtime", choices=SETTINGS)
    args = parser.parse_args()
    if args.action == "check":
        print(json.dumps(check(args.runtime)))
        return
    targets = SETTINGS if args.runtime == "both" else [args.runtime]
    try:
        print(json.dumps({str(SETTINGS[r]): preview(r) for r in targets}, indent=2))
    except (ValueError, OSError, RecursionError) as exc:
        sys.exit(f"guardrails: cannot preview settings: {exc}")


if __name__ == "__main__":
    main()
