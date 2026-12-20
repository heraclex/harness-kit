#!/usr/bin/env python3
"""Single-lead, project-local feedback loop. Run from the project root with Python 3.10+."""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

LOG = Path("_workspace/evolution.jsonl")
ROUTES = ("fix", "challenge", "council", "escalate")
MAX_FAILURES = 8
BRIEF_LIMIT = 5


@dataclass
class Item:
    check: list[str]
    action: str = "build"
    failures: int = 0
    attempts: Counter[str] = field(default_factory=Counter)
    evidence: str = ""
    paused: str = ""

    def fail(self, category: str, evidence: str) -> None:
        self.failures += 1
        self.attempts[category] += 1
        self.evidence = evidence
        if self.attempts.total() >= MAX_FAILURES:
            self.action = "escalate"
        else:
            self.action = ROUTES[self.attempts[category] - 1]

    def report(self) -> dict:
        return {
            "action": "paused" if self.paused else self.action,
            "reason": self.paused,
            "check": self.check,
            "failures": self.failures,
            "attempts": dict(self.attempts),
            "evidence": self.evidence,
        }


@dataclass
class Pattern:
    failures: int = 0
    items: list[str] = field(default_factory=list)
    state: str = "observed"
    enforcer: list[str] = field(default_factory=list)

    def observe(self, item: str) -> None:
        self.failures += 1
        if item not in self.items:
            self.items.append(item)
        if self.enforcer:
            self.state = "regressed"
        elif self.state == "advised" or len(self.items) >= 2:
            self.state = "repeated"


class Ledger:
    def __init__(self):
        self.items: dict[str, Item] = {}
        self.classes: dict[str, Pattern] = {}
        self.lessons: dict[tuple[str, str], dict] = {}
        self.gates: Counter[str] = Counter()

    def status(self) -> dict:
        finished = [i for i in self.items.values() if i.action == "done"]
        return {
            "items": {key: item.report() for key, item in self.items.items()},
            "finished": len(finished),
            "first_pass": sum(not item.failures for item in finished),
            "gates": dict(self.gates),
            "classes": {key: asdict(value) for key, value in self.classes.items()},
            "candidates": [key for key, p in self.classes.items() if p.state in ("repeated", "regressed")],
        }

    def boundary(self, category: str) -> Pattern:
        if category not in self.classes:
            raise ValueError("unknown class: record a failure first")
        if any(i.action not in ("done", "escalate") and not i.paused for i in self.items.values()):
            raise ValueError("wait for a run boundary before evolving")
        return self.classes[category]

    def check_finish(self, event: dict) -> None:
        item = self.items.get(event["item"])
        if not item:
            raise ValueError("unknown item: start it first")
        if item.paused or item.action in ("done", "escalate", "classify"):
            raise ValueError(f"cannot finish: {item.report()['action']}")
        if event["check"] != item.check:
            raise ValueError("completion command changed since start")

    def apply(self, event: dict) -> dict:
        """Reduce a recorded event; never execute commands read from the ledger."""
        op = event["op"]
        if op in ("lesson", "promote"):
            category = event["category"]
            pattern = self.boundary(category)
            if op == "lesson":
                if pattern.enforcer:
                    raise ValueError("repair the enforcer instead of adding prose")
                if len(event["rule"]) > 200:
                    raise ValueError("rule must fit in 200 characters")
                key = (category, event["role"])
                self.lessons.pop(key, None)
                self.lessons[key] = event
                if pattern.state == "observed":
                    pattern.state = "advised"
            else:
                for key in [key for key in self.lessons if key[0] == category]:
                    self.lessons.pop(key)
                pattern.state = "enforced"
                pattern.enforcer = event["check"]
            return asdict(pattern)

        key = event["item"]
        if op == "start":
            if key in self.items:
                raise ValueError("already started: inspect status instead")
            self.items[key] = Item(event["check"])
            return self.items[key].report()
        if key not in self.items:
            raise ValueError("unknown item: start it first")
        item = self.items[key]
        if op == "resume":
            if item.paused:
                item.paused = ""
            elif item.action == "escalate":
                item.attempts.clear()
                item.action = "build"
            else:
                raise ValueError("resume requires a pause or escalation")
        elif item.paused or item.action in ("done", "escalate"):
            raise ValueError(f"cannot {op}: {item.report()['action']}")
        elif op == "pause":
            item.paused = event["reason"]
        elif op == "fail":
            category = event["category"]
            item.fail(category, event["evidence"])
            self.gates[event["gate"]] += 1
            self.classes.setdefault(category, Pattern()).observe(key)
        elif op == "finish":
            self.check_finish(event)
            item.action = "classify" if event["exit"] else "done"
            item.evidence = event["evidence"]
        else:
            raise ValueError(f"unknown operation: {op}")
        return item.report()

    def load(self) -> None:
        if not LOG.exists():
            return
        with LOG.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                try:
                    if not line.endswith("\n"):
                        raise ValueError("incomplete write")
                    self.apply(json.loads(line))
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError(f"{LOG} line {number}: {exc}") from exc


def parse_args(argv: list[str]) -> dict:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("status")
    commands.add_parser("brief").add_argument("role")
    for op in ("start", "finish", "fail", "pause", "resume"):
        cmd = commands.add_parser(op)
        cmd.add_argument("item")
        if op in ("finish", "fail"):
            cmd.add_argument("--evidence", required=True)
        if op == "fail":
            cmd.add_argument("--gate", required=True)
            cmd.add_argument("--class", dest="category", required=True)
        if op == "pause":
            cmd.add_argument("--reason", required=True)
        if op == "resume":
            cmd.add_argument("--decision", required=True)
    lesson = commands.add_parser("lesson")
    lesson.add_argument("category")
    lesson.add_argument("--role", required=True)
    lesson.add_argument("--rule", required=True)
    promote = commands.add_parser("promote")
    promote.add_argument("category")
    promote.add_argument("--bad", required=True)
    promote.add_argument("--enforcer", required=True,
                         help="relative path to the trusted check script")
    expected = promote.add_mutually_exclusive_group(required=True)
    expected.add_argument("--expect", help="expected complete output line")
    expected.add_argument("--expect-contains", dest="expect_contains",
                           help="expected output substring; tracebacks are rejected")

    split = argv.index("--") if "--" in argv else len(argv)
    event = vars(parser.parse_args(argv[:split]))
    for name, text in event.items():
        if text is None:
            continue
        if not text.strip():
            parser.error(f"{name} cannot be blank")
        if name in ("category", "gate", "role") and not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", text):
            parser.error(f"use a stable lowercase slug for {name}")
    if event["op"] in ("start", "finish", "promote"):
        check = argv[split + 1:]
        if not check or not check[0].strip():
            parser.error("supply -- COMMAND [ARG ...]")
        event["check"] = check
    elif split < len(argv):
        parser.error("unexpected check command")
    return event


def run_check(check: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        check, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", timeout=600,
    )


def prove_enforcer(event: dict) -> None:
    bad = Path(event["bad"]).resolve()
    root = Path.cwd().resolve()
    if bad == root:
        raise ValueError("replay in a separate known-bad fixture")
    declared = Path(event["enforcer"])
    if declared.is_absolute():
        raise ValueError("--enforcer must be relative to the project root")
    source = (root / declared).resolve()
    try:
        relative = source.relative_to(root)
    except ValueError as exc:
        raise ValueError("--enforcer must resolve inside the project root") from exc
    if not source.is_file():
        raise ValueError(f"enforcer file does not exist: {relative}")
    fixture_source = bad / relative
    if not fixture_source.is_file() or fixture_source.read_bytes() != source.read_bytes():
        raise ValueError(f"enforcer differs between project and bad fixture: {relative}")
    command_uses_enforcer = False
    for argument in event["check"]:
        path = Path(argument)
        if not path.is_absolute():
            path = root / path
        if path.resolve() == source:
            command_uses_enforcer = True
            break
    if not command_uses_enforcer:
        raise ValueError("--check command must invoke the declared --enforcer file")

    def contains_expected(output: str) -> bool:
        if "Traceback (most recent call last):" in output:
            return False
        if event.get("expect") is not None:
            return event["expect"] in output.splitlines()
        return event["expect_contains"] in output

    red = run_check(event["check"], bad)
    if not 1 <= red.returncode <= 125 or not contains_expected(red.stdout):
        raise ValueError(f"did not reproduce expected failure: exit {red.returncode}\n{red.stdout}")
    green = run_check(event["check"], root)
    if (green.returncode or contains_expected(green.stdout)
            or "Traceback (most recent call last):" in green.stdout):
        raise ValueError(f"fixed check did not pass: exit {green.returncode}\n{green.stdout}")


def execute(ledger: Ledger, event: dict) -> dict | list:
    op = event["op"]
    if op == "status":
        return ledger.status()
    if op == "brief":
        rules = [entry for entry in reversed(ledger.lessons.values()) if entry["role"] == event["role"]]
        return rules[:BRIEF_LIMIT]

    failure = None
    if op == "promote":
        ledger.boundary(event["category"])
        prove_enforcer(event)
    elif op == "finish":
        ledger.check_finish(event)
        green = run_check(event["check"], Path.cwd())
        event["exit"] = green.returncode
        if green.returncode:
            failure = f"check exited {green.returncode}\n{green.stdout}"

    result = ledger.apply(event)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    if failure:
        raise ValueError(f"{failure}\nRecord the class and evidence with fail.")
    return result


if __name__ == "__main__":
    try:
        request = parse_args(sys.argv[1:])
        history = Ledger()
        history.load()
        print(json.dumps(execute(history, request)))
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(f"evolution: {error}")
