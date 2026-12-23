#!/usr/bin/env python3
"""Check a supervised run against a pinned plan and an explicit local transcript export."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import decisions  # noqa: E402
import evolution  # noqa: E402

DIR = "_workspace/audit"
PLAN = f"{DIR}/plan.json"
TRANSCRIPT = f"{DIR}/transcript.jsonl"
REVIEW = f"{DIR}/review.json"
TRAIL = decisions.TRAIL.as_posix()
LOG = evolution.LOG.as_posix()


def unique(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def parse(data: bytes) -> dict:
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    return obj


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def project_path(name: str) -> Path:
    path = Path(name)
    if path.anchor or ".." in path.parts or not path.parts or path.as_posix() != name:
        raise ValueError("expected a project-relative path")
    if any(p.is_symlink() for p in (*path.parents, path)):
        raise ValueError(f"linked project path: {name}")
    return path


def project_bytes(name: str) -> bytes:
    path = project_path(name)
    if not path.is_file():
        raise ValueError("missing, linked or non-regular project file")
    return path.read_bytes()


class Audit:
    def __init__(self, revision: str):
        self.revision = revision
        self.pointer = PLAN
        self.hashes: dict[str, str] = {}
        self.events: dict[str, tuple[int, dict]] = {}
        self.used: set[str] = set()
        self.attention: list[dict] = []
        self.landed: list[str] = []
        self.discarded: list[str] = []
        self.seal = None

    def read(self, path: str) -> bytes:
        self.pointer = path
        data = project_bytes(path)
        self.hashes[path] = digest(data)
        return data

    def gap(self, detail: str, recommendation: str, risk: str) -> None:
        self.attention.append({"evidence": self.pointer, "detail": detail,
                               "recommendation": recommendation, "risk": risk})

    def lines(self, name: str):
        data = self.read(name)
        if not data.endswith(b"\n"):
            raise ValueError("empty or truncated input")
        for number, line in enumerate(data.split(b"\n")[:-1], 1):
            self.pointer = f"{name}:{number}"
            yield number, parse(line)

    def check_plan(self, pin: str, ledger: evolution.Ledger, *, strict: bool) -> dict:
        raw = self.read(PLAN)
        if digest(raw) != pin:
            raise ValueError("plan differs from the approved fingerprint")
        plan = parse(raw)
        if (set(plan) != {"base", "items", "needs", "gates", "gate_files"}
                or not evolution.is_text(plan["base"]) or not isinstance(plan["items"], dict)
                or not isinstance(plan["gate_files"], dict) or not plan["gate_files"]):
            raise ValueError("expected a frozen worklist and gate file fingerprints")
        expected = evolution.Ledger().apply({
            "op": "plan", "items": list(plan["items"]), "gates": plan["gates"],
            "needs": plan["needs"], "base": plan["base"],
        })
        for item, spec in plan["items"].items():
            if (not isinstance(spec, dict) or set(spec) != {"check", "files"}
                    or not evolution.is_names(spec["files"])
                    or len(set(spec["files"])) != len(spec["files"])):
                raise ValueError(f"invalid checks for {item}")
            evolution.validate({"op": "start", "item": item, "check": spec["check"]})
            if strict:
                for name in spec["files"]:
                    path = project_path(name)
                    if name in plan["gate_files"]:
                        raise ValueError(f"{item}: output is a protected gate file: {name}")
                    if path.exists() and not path.is_file():
                        raise ValueError(f"{item}: not a regular output: {name}")
                started = ledger.items.get(item)
                if started and started.check != spec["check"]:
                    raise ValueError(f"{item}: command changed since start")
        for name, sha in plan["gate_files"].items():
            if digest(self.read(name)) != sha:
                raise ValueError("gate file changed since approval")

        if not ledger.plan or {**ledger.plan, "approved": {}} != expected:
            self.pointer = PLAN
            raise ValueError("ledger differs from the frozen worklist")
        return plan

    def load_export(self) -> None:
        for number, event in self.lines(TRANSCRIPT):
            source = event.pop("source", None)
            if not evolution.is_text(source) or source in self.events:
                raise ValueError("missing or duplicate source pointer")
            self.events[source] = (number, event)

    def match(self, ref: str, expected: dict) -> None:
        if not evolution.is_text(ref) or ref not in self.events:
            raise ValueError("missing transcript evidence")
        number, event = self.events[ref]
        self.pointer = f"{self.pointer} -> {TRANSCRIPT}:{number}"
        if ref in self.used or event != expected or ("exit" in event and type(event["exit"]) is not int):
            raise ValueError("reused or unsupported transcript claim")
        self.used.add(ref)

    def read_report(self, key: str, spec: dict) -> dict:
        report = parse(self.read(evolution.report_path(key)))
        if (set(report) != {"item", "revision", "verdict", "run", "files"}
                or report["item"] != key or not evolution.is_text(report["revision"])
                or report["verdict"] != "pass" or not evolution.is_text(report["run"])
                or not isinstance(report["files"], dict) or set(report["files"]) != set(spec["files"])):
            raise ValueError("stale or incomplete gate report")
        refs = [report["run"], *report["files"].values()]
        if not all(map(evolution.is_text, refs)) or len(set(refs)) != len(refs):
            raise ValueError("missing or reused report source")
        return report

    def verify_item(self, key: str, spec: dict, ledger: evolution.Ledger) -> dict:
        self.pointer = f"{PLAN}:items/{key}"
        item = ledger.items.get(key)
        if item is None or item.action != "done":
            raise ValueError("planned item not verified")
        if item.check != spec["check"] or item.evidence != evolution.report_path(key):
            raise ValueError("changed gate or missing report link")
        report = self.read_report(key, spec)
        if report["revision"] != self.revision:
            raise ValueError("stale or incomplete gate report")
        self.match(report["run"], {"kind": "run", "item": key, "revision": self.revision,
                                   "check": spec["check"], "exit": 0})
        for name, ref in report["files"].items():
            sha = digest(self.read(name))
            self.match(ref, {"kind": "file", "item": key, "revision": self.revision,
                             "path": name, "sha256": sha})
        return report

    def verify_trail(self, reports: dict) -> None:
        raw = self.read(TRAIL)
        if not raw.endswith(b"\n"):
            raise ValueError("empty or truncated decision trail")
        if not hasattr(decisions, "parse_rows"):
            raise ValueError("upgrade decisions.py alongside audit.py")
        rows = decisions.parse_rows(raw.decode("utf-8"))
        active = {}
        for index, row in enumerate(rows, 1):
            self.pointer = f"{TRAIL}:{index + 1}"
            if row["id"] != str(index) or not all(row[k].strip() for k in ("ts", "phase", "decision", "why")):
                raise ValueError("invalid decision row or sequence")
            if row["phase"] == "session":
                if (row["decision"] != "start" or row["item"] != "-"
                        or row["evidence"] or row["result"] or row["supersedes"]):
                    raise ValueError("invalid session marker")
                continue
            old = row["supersedes"]
            if old:
                if old not in active or active[old]["item"] != row["item"]:
                    raise ValueError("invalid superseding row")
                del active[old]
                self.discarded.append(f"{TRAIL}:id={old}")
            active[row["id"]] = row

        passed = set()
        for number, row in active.items():
            self.pointer = f"{TRAIL}:id={number}"
            key, outcome, ref = row["item"], row["result"], row["evidence"]
            try:
                if key not in reports or outcome not in ("passed", "checked", "recorded", "discarded"):
                    raise ValueError("open gap, unverified item or unsupported outcome")
                expected = {"kind": "decision", "item": key, "decision": row["decision"],
                            "result": outcome, "row": number}
                if outcome == "passed":
                    expected["support"] = reports[key]["run"]
                if outcome == "checked":
                    if ref not in self.events:
                        raise ValueError("missing file check")
                    support = self.events[ref][1].get("support")
                    if support not in reports[key]["files"].values():
                        raise ValueError("unsupported file check")
                    expected["support"] = support
                self.match(ref, expected)
                if outcome == "passed":
                    passed.add(key)
                elif outcome == "discarded":
                    self.discarded.append(f"{TRAIL}:id={number}")
            except ValueError as exc:
                self.gap(str(exc), f"Verify or supersede row {number} with the lead",
                         "A claimed action has no matching evidence")
        for key in sorted(reports.keys() - passed):
            self.pointer = f"{TRAIL}:item={key}"
            self.gap("missing gate decision", "Record the supported result", "Success is unsubstantiated")

    def verify(self, pin: str) -> None:
        ledger = evolution.Ledger()
        for _, event in self.lines(LOG):
            ledger.apply(event)
        if ledger.clock and ledger.clock.owner:
            self.pointer = LOG
            self.gap(f"active lead session: {ledger.clock.owner}",
                     "Confirm writers have stopped and record session-stop before review",
                     "The active interval and ledger are not final")
            return
        if ledger.audit_pin and ledger.audit_pin != pin:
            raise ValueError("audit fingerprint differs from the last preflight")
        plan = self.check_plan(pin, ledger, strict=bool(ledger.audit_pin))
        assert ledger.plan is not None
        self.load_export()
        for gate in plan["gates"]:
            self.pointer = f"{PLAN}:gates/{gate}"
            decision = ledger.plan["approved"].get(gate)
            if not decision:
                self.gap("pending approval", "Obtain the owner's decision", "Required human stop")
                continue
            approval = {"kind": "approval", "gate": gate, "decision": decision,
                        "revision": self.revision}
            refs = [ref for ref, (_, event) in self.events.items() if event == approval]
            if len(refs) != 1:
                self.gap("missing or stale approval", "Confirm approval on this revision",
                         "The approved revision may differ")
            else:
                self.match(refs[0], approval)
        reports = {}
        for key, spec in plan["items"].items():
            try:
                reports[key] = self.verify_item(key, spec, ledger)
            except ValueError as exc:
                self.gap(str(exc), f"Reconcile {key} and rerun its pinned checks",
                         "Incomplete or stale verification")
        self.verify_trail(reports)
        if self.attention:
            return
        for ref, (number, _) in self.events.items():
            if ref not in self.used:
                self.pointer = f"{TRANSCRIPT}:{number}"
                raise ValueError("unmatched export record; reconcile with the original")

        self.seal = digest(json.dumps(self.hashes, sort_keys=True).encode())
        self.pointer = REVIEW
        review = parse(project_bytes(REVIEW))
        if (review.get("revision") != self.revision or review.get("evidence_sha256") != self.seal
                or review.get("checked_originals") is not True or review.get("verdict") != "approve"
                or not evolution.is_text(review.get("reviewer"))):
            raise ValueError("missing or stale reviewer sign-off")
        self.landed = list(reports)

    def brief(self, pin: str) -> dict:
        try:
            self.verify(pin)
        except (ValueError, OSError, RecursionError) as exc:
            self.gap(str(exc), "Reconcile the evidence and request fresh independent review",
                     "The run cannot be certified")
        waiting = [{k: gap[k] for k in ("recommendation", "evidence", "risk")} for gap in self.attention]
        return {"clean": not self.attention, "certification": "blocked" if self.attention else "certified",
                "revision": self.revision, "landed": self.landed,
                "discarded": self.discarded, "attention": self.attention,
                "decisions_waiting_on_you": waiting, "evidence_sha256": self.seal}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, type=decisions.required)
    parser.add_argument("--plan-sha256", required=True, type=decisions.required)
    args = parser.parse_args()
    result = Audit(args.revision).brief(args.plan_sha256)
    print(json.dumps(result, indent=2))
    return 0 if result["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
