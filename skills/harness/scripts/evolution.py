#!/usr/bin/env python3
"""Single-lead, project-local feedback loop. Run from the project root with Python 3.10+."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

LOG = Path("_workspace/evolution.jsonl")
ROUTES = ("fix", "challenge", "council", "escalate")
MAX_FAILURES = 8
BRIEF_LIMIT = 5
OPS = ("start", "finish", "fail", "pause", "resume", "lesson", "promote", "plan", "approve",
       "drop", "preflight", "session-start", "session-stop", "budget")
ITEM_ID = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
SLUG = r"[a-z][a-z0-9-]{0,63}"
PROGRAM_MODES = ("auto", "human-gate")


def report_path(item: str) -> str:
    return f"_workspace/audit/reports/{item}.json"


def now_ms() -> int:
    return time.time_ns() // 1_000_000


@dataclass
class SessionClock:
    budget_ms: int
    owner: str | None = None
    seen: set[str] = field(default_factory=set)
    handoff: str = ""
    used_ms: int = 0
    last_ms: int = 0

    def elapsed(self, at: int | None) -> int:
        if type(at) is not int or at < self.last_ms:
            raise ValueError("missing session timestamp or clock moved backwards")
        return self.used_ms + (at - self.last_ms if self.owner else 0)

    def report(self, at: int) -> dict:
        used = self.elapsed(at)
        return {"owner": self.owner, "handoff": self.handoff,
                "budget_seconds": self.budget_ms // 1000, "active_seconds": used / 1000,
                "remaining_seconds": max(0, self.budget_ms - used) / 1000, "cost": None}

    def check(self, event: dict) -> None:
        session = event.get("session")
        if event["op"] == "session-start":
            if self.owner:
                raise ValueError(f"session already active: {self.owner}")
            if session in self.seen:
                raise ValueError("session ID already used")
        elif not self.owner or session != self.owner:
            raise ValueError("supply the active session with --session before the command")
        if self.elapsed(event.get("at_ms")) >= self.budget_ms and event["op"] != "session-stop":
            raise ValueError("active time budget exhausted; stop the session and consult the owner")

    def checkpoint(self, event: dict) -> None:
        self.used_ms = self.elapsed(event["at_ms"])
        self.last_ms = event["at_ms"]
        if event["op"] == "session-start":
            self.owner = event["session"]
            self.seen.add(event["session"])
        elif event["op"] == "session-stop":
            self.owner = None
            self.handoff = event["note"]


@dataclass
class Item:
    check: list[str]
    action: str = "build"
    failures: int = 0
    attempts: Counter[str] = field(default_factory=Counter)
    evidence: str = ""
    paused: str = ""
    role: str = ""
    failure_rounds: dict[str, dict[str, str]] = field(default_factory=dict)
    current_round: str = ""
    legacy_rounds: dict[str, int] = field(default_factory=dict)

    def fail(self, category: str, evidence: str, attempt: str | None = None) -> None:
        if attempt is not None:
            round_id = f"explicit:{attempt}"
            if round_id in self.failure_rounds and self.current_round != round_id:
                raise ValueError(f"attempt ID already used: {attempt}")
        else:
            base = f"legacy:{evidence}"
            generation = self.legacy_rounds.get(base, 0)
            round_id = f"{base}:{generation}"
            if self.current_round != round_id and round_id in self.failure_rounds:
                generation += 1
                round_id = f"{base}:{generation}"
            if self.current_round == round_id and category in self.failure_rounds[round_id]:
                generation += 1
                round_id = f"{base}:{generation}"

        routes = self.failure_rounds.get(round_id, {})
        if category in routes and attempt is not None:
            raise ValueError(f"failure class already recorded for attempt {attempt}: {category}")

        self.failures += 1
        self.attempts[category] += 1
        self.evidence = evidence
        if self.attempts.total() >= MAX_FAILURES:
            route = "escalate"
        else:
            route = ROUTES[min(self.attempts[category] - 1, len(ROUTES) - 1)]
        if self.current_round != round_id:
            routes = self.failure_rounds.setdefault(round_id, {})
            if attempt is None:
                self.legacy_rounds[base] = generation
            self.current_round = round_id
        routes[category] = route
        self.action = max(routes.values(), key=ROUTES.index)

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
        self.audit_pin: str | None = None
        self.clock: SessionClock | None = None
        self.findings: list[dict] = []
        self.program: dict | None = None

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
        for finding in self.findings:
            role, category, gate = finding["role"], finding["class"], finding["gate"]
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
            "findings": [dict(finding) for finding in self.findings],
            "unattributed": sum(not finding["role"] for finding in self.findings),
            "briefs": self.brief_report(),
        }
        if self.audit_pin:
            report["audit_plan_sha256"] = self.audit_pin
        if self.clock:
            report["session"] = self.clock.report(now_ms())
        if self.plan is not None:
            report["plan"] = deepcopy(self.plan)
        if self.program:
            report["program"] = dict(self.program)
        return report

    def unmet(self, key: str) -> list[str]:
        plan = self.plan

        def met(dep: str) -> bool:
            if dep in plan["gates"]:
                return dep in plan["approved"]
            return dep in self.items and self.items[dep].action == "done"

        return [dep for dep in plan["needs"].get(key, []) if not met(dep)]

    def next_report(self) -> dict:
        """Summarize the frozen worklist without writing or dispatching."""
        if self.plan is None:
            raise ValueError("no plan: record the worklist with plan first")
        runnable, in_progress, paused, escalated = [], [], [], []
        blocked: dict[str, list[str]] = {}
        verified = 0
        active = [key for key in self.plan["items"] if key not in self.plan["dropped"]]
        for key in active:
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
        complete = bool(active) and verified == len(active) and not pending
        report = {
            "planned": len(active),
            "total_planned": len(self.plan["items"]),
            "verified": verified,
            "dropped": dict(self.plan["dropped"]),
            "runnable": runnable,
            "in_progress": in_progress,
            "blocked": blocked,
            "pending_approvals": pending,
            "paused": paused,
            "escalated": escalated,
            "worklist_complete": complete,
            "milestone_complete": None if self.audit_pin and complete else complete,
            "next": suggestion,
        }
        if self.audit_pin:
            report["certification"] = "not_checked"
        if self.clock:
            session = self.clock.report(now_ms())
            report["session"] = session
            if not session["owner"] or not session["remaining_seconds"]:
                report["next"] = None
        return report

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
        # Optional M2d metadata lives beside the plan, so audited plans compare unchanged.
        program = {key: event[key] for key in ("program", "epic", "mode") if key in event}
        if program and amend:
            raise ValueError("program metadata is recorded by the first plan only")
        if not (is_slug(program.get("program", "x"))
                and re.fullmatch(ITEM_ID, str(program.get("epic", "x")))
                and program.get("mode", "auto") in PROGRAM_MODES):
            raise ValueError("malformed program metadata")
        if self.plan is None and not items:
            raise ValueError("plan at least one item")
        old = self.plan or {"items": [], "gates": [], "needs": {}, "base": base,
                            "approved": {}, "dropped": {}}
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
                if dep in old["dropped"]:
                    raise ValueError(f"dependency was dropped: {dep}")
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
        if program:
            self.program = program
        self.plan = {"items": all_items, "gates": all_gates, "needs": merged,
                     "base": old["base"], "approved": approved,
                     "dropped": dict(old["dropped"])}
        return deepcopy(self.plan)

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
        if self.audit_pin and event["evidence"] != report_path(event["item"]):
            raise ValueError(f"audited finish requires --evidence {report_path(event['item'])}")

    def apply(self, event: dict) -> dict:
        """Reduce a recorded event; never execute commands read from the ledger."""
        if not isinstance(event, dict):
            raise ValueError("malformed event: expected an object")
        op = event.get("op")
        if op not in OPS:
            raise ValueError(f"unknown operation: {op}")
        validate(event)
        if op == "budget":
            # An owner decision, never part of a session: not checked against the old budget.
            if not self.clock or "session" in event:
                raise ValueError("budget changes the clock that the first session-start froze; "
                                 "omit --session")
            self.clock.budget_ms = event["budget_seconds"] * 1000
            return {"budget_seconds": event["budget_seconds"], "decision": event["decision"]}
        if self.clock:
            self.clock.check(event)
            if op == "session-start" and event.get("budget_seconds") is not None:
                raise ValueError("session budget is frozen")
        elif op == "session-start":
            if not self.plan or self.items:
                raise ValueError("start the clock after plan and before the first item")
            budget = event.get("budget_seconds")
            if type(budget) is not int or budget <= 0:
                raise ValueError("first session requires positive --budget-seconds")
            clock = SessionClock(budget * 1000)
            clock.check(event)
            self.clock = clock
        elif "session" in event or op == "session-stop":
            raise ValueError("no active session")
        if op in ("session-start", "session-stop"):
            assert self.clock is not None
            self.clock.checkpoint(event)
            return self.clock.report(event["at_ms"])
        result = self.apply_work(event)
        if self.clock:
            self.clock.checkpoint(event)
        return result

    def apply_work(self, event: dict) -> dict:
        op = event["op"]
        if op == "plan":
            return self.apply_plan(event)
        if op == "preflight":
            if not self.plan or (self.items and not self.audit_pin):
                raise ValueError("opt in after plan and before the first start")
            if self.audit_pin and not is_text(event.get("decision")):
                raise ValueError("re-pinning requires an owner --decision")
            self.audit_pin = event["plan_sha256"]
            return {"audit_plan_sha256": self.audit_pin}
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
            return deepcopy(self.plan)
        if op == "drop":
            if self.plan is None:
                raise ValueError("no plan: only planned items can be dropped")
            key = event["item"]
            if key not in self.plan["items"]:
                raise ValueError(f"not in the plan: {key}")
            if key in self.plan["dropped"]:
                raise ValueError(f"already dropped: {key}")
            item = self.items.get(key)
            if item and item.action == "done":
                raise ValueError(f"cannot drop already verified item: {key}")
            dependents = [target for target, deps in self.plan["needs"].items()
                          if key in deps and target not in self.plan["dropped"]]
            if dependents:
                raise ValueError(f"dependents must be dropped first: {', '.join(dependents)}")
            active = [name for name in self.plan["items"] if name not in self.plan["dropped"]]
            if len(active) <= 1:
                raise ValueError("cannot drop the last active item")
            self.plan["dropped"][key] = event["decision"]
            return dict(self.plan["dropped"])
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
            if self.audit_pin and not event.get("role"):
                raise ValueError("audited start requires a producer --role")
            if key in self.items:
                raise ValueError("already started: inspect status instead")
            if self.plan is not None:
                if key not in self.plan["items"]:
                    raise ValueError(f"not in the plan: {key}; amend the plan first")
                if key in self.plan["dropped"]:
                    raise ValueError(f"cannot start dropped item: {key}")
                unmet = self.unmet(key)
                if unmet:
                    raise ValueError(f"blocked by: {', '.join(unmet)}")
            self.items[key] = Item(event["check"], role=event.get("role", ""))
            return self.items[key].report()
        if key not in self.items:
            raise ValueError("unknown item: start it first")
        if self.plan is not None and key in self.plan["dropped"]:
            raise ValueError(f"cannot {op} dropped item: {key}")
        item = self.items[key]
        if op == "resume":
            if item.paused:
                item.paused = ""
            elif item.action == "escalate":
                item.attempts.clear()
                item.action = "build"
                item.current_round = ""
            else:
                raise ValueError("resume requires a pause or escalation")
        elif item.paused or item.action in ("done", "escalate"):
            raise ValueError(f"cannot {op}: {item.report()['action']}")
        elif op == "pause":
            item.paused = event["reason"]
        elif op == "fail":
            category = event["category"]
            item.fail(category, event["evidence"], event.get("attempt"))
            self.gates[event["gate"]] += 1
            self.findings.append({
                "item": key, "role": event.get("role") or item.role or None, "gate": event["gate"],
                "class": category, "attempt": event.get("attempt"), "evidence": event["evidence"],
                "route": item.failure_rounds[item.current_round][category],
            })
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
    "session-start": {"session": is_slug},
    "session-stop": {"session": is_slug, "note": is_text},
    "preflight": {"plan_sha256": lambda v: is_text(v) and re.fullmatch("[0-9a-f]{64}", v)},
    "start": {"item": is_text, "check": "check"},
    "finish": {"item": is_text, "check": "check", "evidence": is_text,
               "exit": lambda v: isinstance(v, int) and not isinstance(v, bool)},
    "fail": {"item": is_text, "gate": is_slug, "category": is_slug, "evidence": is_text},
    "drop": {"item": is_text, "decision": is_text},
    "pause": {"item": is_text, "reason": is_text},
    "resume": {"item": is_text, "decision": is_text},
    "lesson": {"category": is_slug, "role": is_slug, "rule": is_text},
    "promote": {"category": is_slug, "check": "check"},
    "approve": {"gate": is_slug, "decision": is_text},
    "budget": {"budget_seconds": lambda v: type(v) is int and v > 0, "decision": is_text},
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
    if op == "fail" and "attempt" in event and (
            not isinstance(event["attempt"], str)
            or not re.fullmatch(ITEM_ID, event["attempt"])):
        raise ValueError("malformed fail event: invalid attempt")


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
    parser.add_argument("--session", help="active lead session ID for a clocked worklist")
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("session-start").add_argument("--budget-seconds", type=int)
    commands.add_parser("session-stop").add_argument("--note", required=True)
    budget = commands.add_parser("budget", help="owner decision: change the frozen session budget")
    budget.add_argument("--budget-seconds", type=int, required=True)
    budget.add_argument("--decision", required=True)
    commands.add_parser("status")
    commands.add_parser("next")
    plan = commands.add_parser("plan")
    plan.add_argument("items", nargs="*", metavar="ITEM")
    plan.add_argument("--gate", dest="gates", action="append")
    plan.add_argument("--needs", action="append", metavar="ITEM=DEP[,DEP]")
    plan.add_argument("--base")
    plan.add_argument("--amend", action="store_true")
    plan.add_argument("--decision")
    plan.add_argument("--program", help="program slug (M2d), recorded with the first plan")
    plan.add_argument("--epic", help="epic ID within the program")
    plan.add_argument("--mode", choices=PROGRAM_MODES, help="epic mode within the program")
    preflight = commands.add_parser("preflight", help="opt into the owner-pinned audit before dispatch")
    preflight.add_argument("--plan-sha256", required=True)
    preflight.add_argument("--decision")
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
            cmd.add_argument("--attempt", help="stable ID shared by findings from one attempt")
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
    drop = commands.add_parser("drop")
    drop.add_argument("item")
    drop.add_argument("--decision", required=True)

    split = argv.index("--") if "--" in argv else len(argv)
    event = vars(parser.parse_args(argv[:split]))
    for name, value in event.items():
        if value is None or isinstance(value, int):
            continue
        for text in value if isinstance(value, list) else [value]:
            if not text.strip():
                parser.error(f"{name} cannot be blank")
            if name in ("category", "gate", "gates", "role", "session") and not re.fullmatch(SLUG, text):
                parser.error(f"use a stable lowercase slug for {name}")
            if name in ("items", "epic") and not re.fullmatch(ITEM_ID, text):
                parser.error(f"invalid {name.rstrip('s')} id: {text}")
            if name == "program" and not re.fullmatch(SLUG, text):
                parser.error("use a stable lowercase slug for program")
            if name == "attempt" and not re.fullmatch(ITEM_ID, text):
                parser.error(f"invalid attempt id: {text}")
    if event["session"] is None:
        del event["session"]
    if event["op"] in ("start", "fail") and event["role"] is None:
        del event["role"]
    if event["op"] == "fail" and event["attempt"] is None:
        del event["attempt"]
    if event["op"] == "plan":
        for key in ("program", "epic", "mode"):
            if event[key] is None:
                del event[key]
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


def git_head() -> str | None:
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if head.returncode:
        return None
    return head.stdout.strip() or None


def check_audited_event(ledger: Ledger, event: dict, pin: str) -> None:
    # The standalone ledger does not need the audit helpers until the lead opts in.
    sys.dont_write_bytecode = True
    try:
        from audit import Audit
    except ImportError as exc:
        raise ValueError("install matching audit.py and decisions.py alongside evolution.py") from exc
    audit = Audit("")
    plan = audit.check_plan(pin, ledger, strict=True)
    if event["op"] == "preflight":
        return
    key = event["item"]
    spec = plan["items"].get(key)
    if not spec or spec["check"] != event["check"]:
        raise ValueError(f"{key}: command differs from the approved plan")
    if event["op"] == "finish":
        audit.read_report(key, spec)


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

    if op != "budget" and (ledger.clock or op == "session-start"):
        event["at_ms"] = now_ms()
    if ledger.clock and op != "budget":
        ledger.clock.check(event)
    elif "session" in event and op not in ("session-start", "budget"):
        raise ValueError("no active session")

    failure = None
    if op == "preflight":
        check_audited_event(ledger, event, event["plan_sha256"])
    elif op == "start" and ledger.audit_pin:
        check_audited_event(ledger, event, ledger.audit_pin)
    elif op == "promote":
        ledger.boundary(event["category"])
        prove_enforcer(event)
    elif op == "fail" and "role" not in event:
        owner = ledger.items.get(event["item"])
        if owner and owner.role:
            event["role"] = owner.role
    elif op == "finish":
        ledger.check_finish(event)
        if ledger.audit_pin:
            check_audited_event(ledger, event, ledger.audit_pin)
        green = run_check(event["check"], Path.cwd())
        event["exit"] = green.returncode
        if green.returncode:
            failure = f"check exited {green.returncode}\n{green.stdout}"

    if ledger.clock and op in ("finish", "promote"):
        # A long check can cross the deadline. Do not accept a late result.
        event["at_ms"] = now_ms()
    result = ledger.apply(event)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    if failure:
        raise ValueError(f"{failure}\nRecord the class and evidence with fail.")
    return result


def run(request: dict) -> dict | list:
    history = Ledger()
    if request["op"] in ("status", "next", "brief"):
        history.load()
        return execute(history, request)
    # A clock requires an existing plan. Serialize the entire read/check/append cycle.
    if fcntl and LOG.exists():
        with LOG.open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            history.load()
            return execute(history, request)
    history.load()
    if history.clock or request["op"] == "session-start":
        raise ValueError("clocked sessions require an existing plan and POSIX file locking")
    return execute(history, request)


if __name__ == "__main__":
    try:
        print(json.dumps(run(parse_args(sys.argv[1:]))))
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(f"evolution: {error}")
