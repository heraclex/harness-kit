#!/usr/bin/env python3
"""Single-lead, project-local feedback loop. Run from the project root with Python 3.10+."""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

LOG = Path("_workspace/evolution.jsonl")
ROUTES = ("fix", "challenge", "council", "escalate")
MAX_FAILURES = 8
BRIEF_LIMIT = 5
OPS = ("start", "finish", "fail", "pause", "resume", "lesson", "promote", "plan", "approve")
ITEM_ID = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
SLUG = r"[a-z][a-z0-9-]{0,63}"
EXPECT_FIELDS = {"line": "expect", "contains": "expect_contains", "test": "expect_test"}
TRACEBACK = "Traceback (most recent call last):"


@dataclass
class Item:
    check: list[str]
    action: str = "build"
    failures: int = 0
    attempts: Counter[str] = field(default_factory=Counter)
    evidence: str = ""
    paused: str = ""
    role: str = ""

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
        self.plan: dict | None = None
        self.failures: list[tuple[str, str, str]] = []

    def role_report(self) -> dict:
        roles: dict[str, dict] = {}

        def entry(role: str) -> dict:
            return roles.setdefault(role, {"failures": 0, "classes": {}, "caught_by": {},
                                           "owned": 0, "finished": 0, "first_pass": 0})

        for item in self.items.values():
            if item.role:
                stats = entry(item.role)
                stats["owned"] += 1
                if item.action == "done":
                    stats["finished"] += 1
                    stats["first_pass"] += not item.failures
        for role, category, gate in self.failures:
            if role:
                stats = entry(role)
                stats["failures"] += 1
                stats["classes"][category] = stats["classes"].get(category, 0) + 1
                stats["caught_by"][gate] = stats["caught_by"].get(gate, 0) + 1
        return roles

    def brief_report(self) -> dict:
        briefs: dict[str, dict] = {}
        for category, role in reversed(self.lessons):
            brief = briefs.setdefault(role, {"active": [], "dropped": []})
            bucket = "active" if len(brief["active"]) < BRIEF_LIMIT else "dropped"
            brief[bucket].append(category)
        return briefs

    def status(self) -> dict:
        finished = [i for i in self.items.values() if i.action == "done"]
        report = {
            "items": {key: item.report() for key, item in self.items.items()},
            "finished": len(finished),
            "first_pass": sum(not item.failures for item in finished),
            "gates": dict(self.gates),
            "classes": {key: asdict(value) for key, value in self.classes.items()},
            "candidates": [key for key, p in self.classes.items() if p.state in ("repeated", "regressed")],
            "roles": self.role_report(),
            "unattributed": sum(not role for role, _, _ in self.failures),
            "briefs": self.brief_report(),
        }
        if self.plan is not None:
            report["plan"] = {
                "items": list(self.plan["items"]),
                "gates": list(self.plan["gates"]),
                "needs": {key: list(deps) for key, deps in self.plan["needs"].items()},
                "base": self.plan["base"],
                "approved": dict(self.plan["approved"]),
            }
        return report

    def unmet(self, key: str) -> list[str]:
        plan = self.plan

        def met(dep: str) -> bool:
            if dep in plan["gates"]:
                return dep in plan["approved"]
            return dep in self.items and self.items[dep].action == "done"

        return [dep for dep in plan["needs"].get(key, []) if not met(dep)]

    def next_report(self) -> dict:
        """Summarize the frozen worklist; pure, so read-only viewers can reuse it."""
        if self.plan is None:
            raise ValueError("no plan: record the worklist with plan first")
        runnable, in_progress, paused, escalated = [], [], [], []
        blocked: dict[str, list[str]] = {}
        verified = 0
        for key in self.plan["items"]:
            item = self.items.get(key)
            if item is None:
                unmet = self.unmet(key)
                if unmet:
                    blocked[key] = unmet
                else:
                    runnable.append(key)
            elif item.action == "done":
                verified += 1
            elif item.paused:
                paused.append(key)
            elif item.action == "escalate":
                escalated.append(key)
            else:
                in_progress.append({"item": key, "action": item.action})
        pending = [gate for gate in self.plan["gates"] if gate not in self.plan["approved"]]
        suggestion = in_progress[0]["item"] if in_progress else (runnable[0] if runnable else None)
        return {
            "planned": len(self.plan["items"]),
            "verified": verified,
            "runnable": runnable,
            "in_progress": in_progress,
            "blocked": blocked,
            "pending_approvals": pending,
            "paused": paused,
            "escalated": escalated,
            "milestone_complete": verified == len(self.plan["items"]) and not pending,
            "next": suggestion,
        }

    def apply_plan(self, event: dict) -> dict:
        items, gates = event.get("items"), event.get("gates", [])
        needs, base = event.get("needs", {}), event.get("base")
        amend, decision = event.get("amend", False), event.get("decision")
        if not (is_names(items) and is_names(gates) and isinstance(needs, dict)
                and all(isinstance(key, str) and is_names(deps) for key, deps in needs.items())
                and isinstance(amend, bool) and (base is None or isinstance(base, str))):
            raise ValueError("malformed plan event")
        if self.plan is None and amend:
            raise ValueError("no plan to amend: run plan without --amend first")
        if self.plan is not None and not amend:
            raise ValueError("plan is frozen: add to it with --amend --decision")
        if amend and not (isinstance(decision, str) and decision.strip()):
            raise ValueError("--amend requires --decision")
        if not amend and decision is not None:
            raise ValueError("--decision is only recorded with --amend")
        if self.plan is None and not items:
            raise ValueError("plan at least one item")
        old = self.plan or {"items": [], "gates": [], "needs": {}, "base": base, "approved": {}}
        seen = set(old["items"]) | set(old["gates"])
        for name, pattern in [(n, ITEM_ID) for n in items] + [(g, SLUG) for g in gates]:
            if not isinstance(name, str) or not re.fullmatch(pattern, name):
                raise ValueError(f"invalid item or gate name: {name!r}")
            if name in seen:
                raise ValueError(f"duplicate name: {name}")
            seen.add(name)
        if self.plan is None:
            missing = [key for key in self.items if key not in items]
            if missing:
                raise ValueError(f"include started items in the plan: {', '.join(missing)}")
        all_items, all_gates = old["items"] + items, old["gates"] + gates
        merged = {key: list(deps) for key, deps in old["needs"].items()}
        added = 0
        for target, deps in needs.items():
            if target not in all_items:
                raise ValueError(f"--needs target is not a planned item: {target}")
            for dep in deps:
                if dep not in all_items and dep not in all_gates:
                    raise ValueError(f"unknown dependency for {target}: {dep}")
                if dep in merged.setdefault(target, []):
                    continue
                met = (dep in old["approved"] if dep in all_gates
                       else dep in self.items and self.items[dep].action == "done")
                if target in self.items and not met:
                    raise ValueError(f"started item {target} cannot depend on unmet {dep}")
                merged[target].append(dep)
                added += 1
        if amend and not (items or gates or added):
            raise ValueError("an amendment must add new items, gates or dependencies")
        cycle = find_cycle(all_items, merged)
        if cycle:
            raise ValueError(f"dependency cycle: {' -> '.join(cycle)}")
        approved = dict(old["approved"])
        self.plan = {"items": all_items, "gates": all_gates, "needs": merged,
                     "base": old["base"], "approved": approved}
        return self.status()["plan"]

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
        if not isinstance(event, dict):
            raise ValueError("malformed event: expected an object")
        op = event.get("op")
        if op not in OPS:
            raise ValueError(f"unknown operation: {op}")
        validate(event)
        if op == "plan":
            return self.apply_plan(event)
        if op == "approve":
            gate = event["gate"]
            if self.plan is None:
                raise ValueError("no plan: declare gates with plan --gate first")
            if gate not in self.plan["gates"]:
                raise ValueError(f"gate not declared in the plan: {gate}")
            if gate in self.plan["approved"]:
                raise ValueError(f"gate already approved: {gate}")
            if not (isinstance(event["decision"], str) and event["decision"].strip()):
                raise ValueError("approve requires --decision")
            self.plan["approved"][gate] = event["decision"]
            return self.status()["plan"]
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
            if self.plan is not None:
                if key not in self.plan["items"]:
                    raise ValueError(f"not in the plan: {key}; amend the plan first")
                unmet = self.unmet(key)
                if unmet:
                    raise ValueError(f"blocked by: {', '.join(unmet)}")
            self.items[key] = Item(event["check"], role=event.get("role", ""))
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
            self.failures.append((event.get("role") or item.role, category, event["gate"]))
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
                    event = json.loads(line)
                    if event["op"] not in OPS:
                        raise ValueError(
                            f"unknown operation {event['op']!r}: written by a newer "
                            "evolution.py; upgrade the helper")
                    self.apply(event)
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError(f"{LOG} line {number}: {exc}") from exc


def is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_slug(value) -> bool:
    return isinstance(value, str) and re.fullmatch(SLUG, value) is not None


FIELDS = {
    "start": {"item": is_text, "check": "check"},
    "finish": {"item": is_text, "check": "check", "evidence": is_text,
               "exit": lambda v: isinstance(v, int) and not isinstance(v, bool)},
    "fail": {"item": is_text, "gate": is_slug, "category": is_slug, "evidence": is_text},
    "pause": {"item": is_text, "reason": is_text},
    "resume": {"item": is_text, "decision": is_text},
    "lesson": {"category": is_slug, "role": is_slug, "rule": is_text},
    "promote": {"category": is_slug, "check": "check"},
    "approve": {"gate": is_slug, "decision": is_text},
}


def validate(event: dict) -> None:
    """Check every field an operation reads before the reducer mutates any state."""
    op = event["op"]
    for name, valid in FIELDS.get(op, {}).items():
        if name not in event:
            raise ValueError(f"malformed {op} event: missing {name}")
        value = event[name]
        if valid == "check":
            ok = is_names(value) and bool(value) and bool(value[0].strip())
        else:
            ok = valid(value)
        if not ok:
            raise ValueError(f"malformed {op} event: invalid {name}")
    if op in ("start", "fail") and "role" in event and not is_slug(event["role"]):
        raise ValueError(f"malformed {op} event: invalid role")
    if op == "promote":
        # Legacy promote events carry neither expect_mode nor expect_test and load unchanged.
        if ("expect_mode" in event) != ("expect_test" in event):
            raise ValueError("malformed promote event: expect_mode and expect_test go together")
        if "expect_mode" not in event:
            return
        mode = event["expect_mode"]
        if not isinstance(mode, str) or mode not in EXPECT_FIELDS:
            raise ValueError("malformed promote event: invalid expect_mode")
        for other_mode, name in EXPECT_FIELDS.items():
            value = event.get(name)
            if other_mode == mode:
                if not is_text(value) or (mode == "test" and (
                        test_id_error(value) or test_command_error(event["check"], value))):
                    raise ValueError(f"malformed promote event: invalid {name}")
            elif value is not None:
                raise ValueError(f"malformed promote event: {name} contradicts {mode} mode")


def is_names(value) -> bool:
    return isinstance(value, list) and all(isinstance(name, str) for name in value)


def find_cycle(items: list[str], needs: dict[str, list[str]]) -> list[str]:
    state: dict[str, int] = {}
    path: list[str] = []

    def visit(key: str) -> list[str]:
        state[key] = 1
        path.append(key)
        for dep in needs.get(key, []):
            if dep not in needs and dep not in items:
                continue
            if state.get(dep) == 1:
                return path[path.index(dep):] + [dep]
            if not state.get(dep):
                found = visit(dep)
                if found:
                    return found
        path.pop()
        state[key] = 2
        return []

    for key in items:
        if not state.get(key):
            found = visit(key)
            if found:
                return found
    return []


def parse_args(argv: list[str]) -> dict:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("status")
    commands.add_parser("next")
    plan = commands.add_parser("plan")
    plan.add_argument("items", nargs="*", metavar="ITEM")
    plan.add_argument("--gate", dest="gates", action="append")
    plan.add_argument("--needs", action="append", metavar="ITEM=DEP[,DEP]")
    plan.add_argument("--base")
    plan.add_argument("--amend", action="store_true")
    plan.add_argument("--decision")
    approve = commands.add_parser("approve")
    approve.add_argument("gate")
    approve.add_argument("--decision", required=True)
    commands.add_parser("brief").add_argument("role")
    for op in ("start", "finish", "fail", "pause", "resume"):
        cmd = commands.add_parser(op)
        cmd.add_argument("item")
        if op in ("finish", "fail"):
            cmd.add_argument("--evidence", required=True)
        if op == "fail":
            cmd.add_argument("--gate", required=True)
            cmd.add_argument("--class", dest="category", required=True)
        if op in ("start", "fail"):
            cmd.add_argument("--role")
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
    expected.add_argument(
        "--expect-test", dest="expect_test", metavar="TEST_ID",
        help="fully qualified unittest id (module.Class.method, defined in --enforcer) "
             "that must fail by AssertionError inside the test method on the bad fixture "
             "and pass on the project; the check must be INTERPRETER -m unittest TEST_ID. "
             "The helper runs the test itself and reads a structured report, not runner "
             "output. pytest is not supported yet")

    split = argv.index("--") if "--" in argv else len(argv)
    event = vars(parser.parse_args(argv[:split]))
    for name, value in event.items():
        if value is None or isinstance(value, bool):
            continue
        for text in value if isinstance(value, list) else [value]:
            if not text.strip():
                parser.error(f"{name} cannot be blank")
            if name in ("category", "gate", "gates", "role") and not re.fullmatch(SLUG, text):
                parser.error(f"use a stable lowercase slug for {name}")
            if name == "items" and not re.fullmatch(ITEM_ID, text):
                parser.error(f"invalid item id: {text}")
    if event["op"] in ("start", "fail") and event["role"] is None:
        del event["role"]
    if event["op"] == "promote" and event["expect_test"] is not None and test_id_error(
            event["expect_test"]):
        parser.error(test_id_error(event["expect_test"]))
    if event["op"] == "promote":
        event["expect_mode"] = ("test" if event["expect_test"] is not None else
                                "contains" if event["expect_contains"] is not None else "line")
    if event["op"] == "plan":
        event["gates"] = event["gates"] or []
        needs: dict[str, list[str]] = {}
        for spec in event["needs"] or []:
            target, sep, deps = spec.partition("=")
            names = [dep.strip() for dep in deps.split(",")]
            if not sep or not re.fullmatch(ITEM_ID, target.strip()) or not all(
                    re.fullmatch(ITEM_ID, dep) for dep in names):
                parser.error(f"use --needs ITEM=DEP[,DEP]: {spec}")
            bucket = needs.setdefault(target.strip(), [])
            bucket.extend(dep for dep in names if dep not in bucket)
        event["needs"] = needs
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


UNITTEST_ID = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){2,}")
# Runs exactly one unittest id and reports a structured verdict on a line prefixed with a
# nonce the helper generated; the nonce leaves argv before the test module is imported.
RUNNER = r"""
import importlib, inspect, json, os, sys, unittest
nonce = sys.argv.pop(1)
test_id = sys.argv.pop(1)


def emit(**fields):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os.write(1, ("\n" + nonce + json.dumps(fields) + "\n").encode())


def name(kind):
    return f"{kind.__module__}.{kind.__qualname__}"


def load():
    module_name, class_name, method_name = test_id.rsplit(".", 2)
    module = importlib.import_module(module_name)
    cls = getattr(module, class_name, None)
    if not (isinstance(cls, type) and issubclass(cls, unittest.TestCase)
            and cls.__module__ == module_name and cls.__qualname__ == class_name):
        raise LookupError(f"{module_name}.{class_name} is not a TestCase defined there")
    method = inspect.getattr_static(cls, method_name, None)
    if not inspect.isfunction(method) or not method_name.startswith(
            unittest.TestLoader.testMethodPrefix):
        raise LookupError(f"{test_id} is not a test method")
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromName(test_id)
    tests = []

    def flatten(item):
        if isinstance(item, unittest.TestSuite):
            for child in item:
                flatten(child)
        else:
            tests.append(item)

    flatten(suite)
    if loader.errors or len(tests) != 1 or not isinstance(tests[0], cls) \
            or tests[0].id() != test_id:
        raise LookupError(f"{test_id} did not resolve to exactly one test method")
    return module, suite, inspect.unwrap(method).__code__


class Result(unittest.TestResult):
    def __init__(self, code):
        super().__init__()
        self.code, self.events = code, []

    def record(self, outcome, err=None):
        if err is None:
            self.events.append((outcome, None, None, None))
            return
        frames, tb = [], err[2]
        while tb is not None:
            frames.append(tb.tb_frame.f_code)
            tb = tb.tb_next
        self.events.append((outcome, name(err[0]), issubclass(err[0], AssertionError),
                            self.code in frames))

    def addSuccess(self, test):
        super().addSuccess(test)
        self.record("success")

    def addFailure(self, test, err):
        self.record("failure", err)
        super().addFailure(test, err)

    def addError(self, test, err):
        self.record("error", err)
        super().addError(test, err)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.record("skip")

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.record("expected_failure")

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.record("unexpected_success")

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.record("failure" if issubclass(err[0], test.failureException) else "error", err)
        super().addSubTest(test, subtest, err)


try:
    module, suite, code = load()
except BaseException as exc:
    emit(load_error=f"{name(type(exc))}: {exc}")
    raise SystemExit(0)
result = Result(code)
body_ran = False


def profile(frame, event, arg):
    global body_ran
    if event == "call" and frame.f_code is code:
        body_ran = True


# A wrapper may return without calling the test body; only a body that ran can pass.
sys.setprofile(profile)
try:
    suite.run(result)
finally:
    sys.setprofile(None)
outcomes = [event[0] for event in result.events]
failures = [event for event in result.events if event[0] == "failure"]
if "error" in outcomes:
    outcome = "error"
elif failures and len(failures) == len(outcomes):
    outcome = "failure"
elif outcomes == ["success"]:
    outcome = "success"
else:
    outcome = outcomes[0] if len(set(outcomes)) == 1 else "mixed"
emit(tests_run=result.testsRun, outcome=outcome, outcomes=outcomes,
     exception=failures[0][1] if failures else None,
     assertion=bool(failures) and all(event[2] for event in failures),
     in_test_method=bool(failures) and all(event[3] for event in failures),
     body_ran=body_ran,
     module_file=os.path.realpath(module.__file__ or ""),
     test_file=os.path.realpath(code.co_filename))
"""


def test_id_error(test_id) -> str | None:
    """Explain why a value cannot name a test for --expect-test, or return None."""
    if not isinstance(test_id, str):
        return "--expect-test must be text"
    if "::" in test_id:
        return "--expect-test supports unittest ids only; pytest node ids are not supported yet"
    if not UNITTEST_ID.fullmatch(test_id):
        return "--expect-test needs a fully qualified unittest id: module.Class.method"
    return None


def test_command_error(check, test_id: str) -> str | None:
    if not (isinstance(check, list) and len(check) == 4 and check[1:] == ["-m", "unittest", test_id]):
        return f"with --expect-test the check must be exactly: INTERPRETER -m unittest {test_id}"
    return None


def run_test(check: list[str], cwd: Path, test_id: str) -> dict:
    """Run one unittest id through RUNNER; only the nonce-prefixed last report counts."""
    nonce = f"evolution-{secrets.token_hex(16)}:"
    run = run_check([check[0], "-c", RUNNER, nonce, test_id], cwd)
    reports = [line[len(nonce):] for line in run.stdout.splitlines() if line.startswith(nonce)]
    if not reports:
        raise ValueError(f"runner produced no report (exit {run.returncode})\n{run.stdout}")
    try:
        report = json.loads(reports[-1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"runner report is not JSON: {exc}") from None
    if not isinstance(report, dict):
        raise ValueError("runner report is not an object")
    if "load_error" in report:
        raise ValueError(f"could not load {test_id}: {report['load_error']}\n{run.stdout}")
    if run.returncode != 0:
        raise ValueError(f"runner exited {run.returncode} after reporting\n{run.stdout}")
    return report


def prove_test(event: dict, root: Path, bad: Path, relative: Path) -> None:
    """Prove a unittest regression test without trusting the runner's human output.

    Tracebacks in output are irrelevant here: the verdict comes from a structured
    report, and a crash is refused because it is an error or a non-AssertionError.
    """
    test_id = event["expect_test"]
    problem = test_id_error(test_id) or test_command_error(event["check"], test_id)
    if problem:
        raise ValueError(problem)
    if Path(*test_id.split(".")[:-2]).with_suffix(".py") != relative:
        raise ValueError(f"{test_id} is not defined in the declared --enforcer {relative}")

    def verdict(tree: Path, expect: str) -> str | None:
        report = run_test(event["check"], tree, test_id)
        enforcer = str((tree / relative).resolve())
        if report.get("module_file") != enforcer:
            return f"{test_id} loaded from {report.get('module_file')}, not the enforcer"
        if report.get("test_file") != enforcer:
            return f"{test_id} test body is defined in {report.get('test_file')}, not the enforcer"
        if type(report.get("tests_run")) is not int or report["tests_run"] != 1:
            return f"expected exactly one test to run, ran {report.get('tests_run')}"
        if report.get("outcome") != expect:
            return (f"outcome {report.get('outcome')} {report.get('outcomes')} "
                    f"(exception {report.get('exception')})")
        if expect == "failure" and report.get("assertion") is not True:
            return f"failure raised {report.get('exception')}, not an AssertionError"
        if expect == "failure" and report.get("in_test_method") is not True:
            return "failure was not raised inside the test method (setUp/tearDown?)"
        if report.get("body_ran") is not True:
            return "the test body did not run"
        return None

    try:
        problem = verdict(bad, "failure")
    except ValueError as exc:
        problem = str(exc)
    if problem:
        raise ValueError(f"did not reproduce expected failure: {problem}")
    try:
        problem = verdict(root, "success")
    except ValueError as exc:
        problem = str(exc)
    if problem:
        raise ValueError(f"fixed check did not pass: {problem}")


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
    if event.get("expect_test") is not None:
        prove_test(event, root, bad, relative)
        return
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
        if TRACEBACK in output:
            return False
        if event.get("expect") is not None:
            return event["expect"] in output.splitlines()
        return event["expect_contains"] in output

    red = run_check(event["check"], bad)
    if not 1 <= red.returncode <= 125 or not contains_expected(red.stdout):
        raise ValueError(f"did not reproduce expected failure: exit {red.returncode}\n{red.stdout}")
    green = run_check(event["check"], root)
    if (green.returncode or contains_expected(green.stdout)
            or TRACEBACK in green.stdout):
        raise ValueError(f"fixed check did not pass: exit {green.returncode}\n{green.stdout}")


def git_head() -> str | None:
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if head.returncode:
        return None
    return head.stdout.strip() or None


def execute(ledger: Ledger, event: dict) -> dict | list:
    op = event["op"]
    if op == "status":
        return ledger.status()
    if op == "next":
        return ledger.next_report()
    if op == "plan" and event["base"] is None:
        event["base"] = git_head()
    if op == "brief":
        rules = [entry for entry in reversed(ledger.lessons.values()) if entry["role"] == event["role"]]
        return rules[:BRIEF_LIMIT]

    failure = None
    if op == "promote":
        ledger.boundary(event["category"])
        prove_enforcer(event)
    elif op == "fail" and "role" not in event:
        owner = ledger.items.get(event["item"])
        if owner and owner.role:
            event["role"] = owner.role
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
