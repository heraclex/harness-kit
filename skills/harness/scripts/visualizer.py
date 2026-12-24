#!/usr/bin/env python3
"""Read-only viewer on 127.0.0.1: live state, agent-team activity and replay of a workspace.

Run from the project root with Python 3.10+:

    python3 scripts/visualizer.py [--port N]          serve the viewer (read-only)
    python3 scripts/visualizer.py export --out FILE   write the replay as one offline HTML file
"""

import argparse
import base64
import bisect
import gzip
import json
import os
import re
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.dont_write_bytecode = True  # a viewer must not create files, not even bytecode caches
sys.path.insert(0, str(Path(__file__).resolve().parent))

import decisions  # noqa: E402
import evolution  # noqa: E402
import traces  # noqa: E402
from redaction import SECRET_PATTERNS, redact, redact_value  # noqa: E402,F401 - re-exported

WORKSPACE = "_workspace"
HOST = "127.0.0.1"
LIST_LIMIT = 500
FILE_LIMIT = 256 * 1024
POLL_SECONDS = 1.0
HEARTBEAT_SECONDS = 15.0
TIMELINE_LIMIT = 300
FRAME_LIMIT = 400
MARK_LIMIT = 200
EVENT_LIMIT = 5000  # trace events embedded in a replay bundle
SCOPE = re.compile(r"E\d{2}")
# program.PHASES; the viewer reads the journal without importing the program driver.
PHASES = ("start", "expand", "prepare", "certified", "archive", "publish", "merged")
# State keys that do not change with the replay cursor.
STATIC = ("files", "files_capped", "verdicts", "incomplete_runs", "unreadable_verdicts", "limits",
          "scopes", "span", "marks", "trace_faults")
CSP = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"
BUNDLE_SLOT = "__HARNESS_BUNDLE__"
CSP_SLOT = "<!--HARNESS_CSP-->"


def inside(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def reduce_events(events: list) -> evolution.Ledger:
    ledger = evolution.Ledger()
    for event in events:
        ledger.apply(event)
    return ledger


def report_of(ledger: evolution.Ledger) -> tuple[dict, dict | None]:
    return ledger.status(), (ledger.next_report() if ledger.plan is not None else None)


def report_at(ledger: evolution.Ledger, at: int | None = None) -> tuple[dict, dict | None]:
    """The ledger reports, with the session clock read at `at` instead of now when replaying."""
    if at is None or not ledger.clock:
        return report_of(ledger)
    clock, ledger.clock = ledger.clock, None
    try:
        status, nxt = report_of(ledger)
    finally:
        ledger.clock = clock
    session = clock.report(max(at, clock.last_ms))
    status["session"] = session
    if nxt is not None:
        nxt["session"] = dict(session)
        if not session["owner"] or not session["remaining_seconds"]:
            nxt["next"] = None
    return status, nxt


def fault(line: int, error: Exception | str) -> dict:
    message = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
    return {"line": line, "message": message}


def effective_times(stamps) -> list[int]:
    """Times that never go backwards: untimed entries take the previous time, or the first."""
    stamps = [stamp if isinstance(stamp, int) and not isinstance(stamp, bool) else None
              for stamp in stamps]
    current = next((stamp for stamp in stamps if stamp is not None), 0)
    out = []
    for stamp in stamps:
        if stamp is not None and stamp > current:
            current = stamp
        out.append(current)
    return out


def parse_ledger(path: Path) -> dict:
    """Read the ledger once: the valid prefix, each event's time, and the first problem."""
    out = {"events": [], "times": [], "error": None, "warning": None}
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return out
    except OSError as error:
        out["error"] = fault(0, f"unreadable: {error}")
        return out
    lines = data.split(b"\n")
    tail = lines.pop()  # bytes after the final newline: empty, or a write in progress
    events = out["events"]
    for number, raw in enumerate(lines, 1):
        try:
            event = json.loads(raw.decode("utf-8"))
            if not isinstance(event, dict):
                raise ValueError("event must be an object")
        except (ValueError, UnicodeDecodeError) as problem:
            out["error"] = fault(number, problem)
            break
        events.append(event)
    if out["error"] is None and tail:
        try:
            if not isinstance(json.loads(tail.decode("utf-8")), dict):
                raise ValueError("event must be an object")
            out["warning"] = "last line has no newline yet (write in progress); not applied"
        except (ValueError, UnicodeDecodeError):
            out["error"] = fault(len(lines) + 1, "truncated or unparseable final line")
    out["times"] = effective_times(event.get("at_ms") for event in events)
    return out


class LedgerCursor:
    """Replays a parsed ledger forward, so replay at increasing times reuses earlier work.

    The reducer is not assumed to be transactional: after a failure the valid prefix is
    replayed again into a fresh Ledger."""

    def __init__(self, parsed: dict):
        self.parsed = parsed
        self.reset()

    def reset(self) -> None:
        self.ledger, self.applied, self.error = evolution.Ledger(), 0, None

    def advance(self, count: int) -> None:
        events = self.parsed["events"]
        if count < self.applied:
            self.reset()
        while self.applied < count and self.error is None:
            try:
                self.ledger.apply(events[self.applied])
            except Exception as problem:  # noqa: BLE001 - any failure means the replay stops here
                self.error = fault(self.applied + 1, problem)
                self.ledger = reduce_events(events[:self.applied])  # drop any half-applied event
                break
            self.applied += 1

    def report(self, count: int, at: int | None = None) -> dict:
        """State after the first `count` events; on any problem, the state reached before it."""
        self.advance(count)
        events = self.parsed["events"]
        whole = count >= len(events)  # parse problems sit after the last parsed event
        failed = self.error if count > self.applied else None  # the failing event is outside a shorter prefix
        error = failed or (self.parsed["error"] if whole else None)
        ledger, applied = self.ledger, self.applied
        try:
            status, nxt = report_at(ledger, at)
        except Exception as problem:  # noqa: BLE001 - reports cannot show this data
            applied = first_unreportable(events[:applied], at)
            error = fault(applied + 1, problem) if applied < len(events) else error
            status, nxt = report_at(reduce_events(events[:applied]), at)
        return {"status": status, "next": nxt, "events": applied,
                "ledger_warning": self.parsed["warning"] if whole else None, "ledger_error": error}


def replay_ledger(path: Path) -> dict:
    """Replay the whole ledger; on any problem report the state reached before the offending line."""
    parsed = parse_ledger(path)
    return LedgerCursor(parsed).report(len(parsed["events"]))


def first_unreportable(events: list, at: int | None = None) -> int:
    """Failure path only: the length of the longest prefix whose reports still work."""
    ledger = evolution.Ledger()
    for count, event in enumerate(events, 1):
        ledger.apply(event)
        try:
            report_at(ledger, at)
        except Exception:  # noqa: BLE001
            return count - 1
    return len(events)


def read_decisions(path: Path) -> dict:
    out = {"rows": [], "times": [], "error": None}
    try:
        out["rows"] = decisions.read_rows(path)
    except (ValueError, OSError) as error:
        out["error"] = str(error)
    out["times"] = effective_times(traces.parse_ts(row["ts"]) for row in out["rows"])
    return out


def decisions_upto(rows: list) -> list:
    replaced = {row["supersedes"] for row in rows if row["supersedes"]}
    return [dict(row, superseded=row["id"] in replaced) for row in rows]


def read_verdicts(base: Path) -> tuple[list, list, list]:
    verdicts, incomplete, unreadable = [], [], []
    root = base / "evaluations"
    if not root.is_dir():
        return verdicts, incomplete, unreadable
    for run in sorted(root.iterdir()):
        if run.is_symlink() or not run.is_dir():
            continue
        report = run / "benchmark.json"
        if not report.is_file():
            incomplete.append(run.name)
            continue
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
            verdicts.append({"run": run.name, **{key: data.get(key) for key in (
                "decision", "reason", "counts", "slot_wins", "judge_slot_wins", "calls", "cost_usd")}})
        except (OSError, ValueError, AttributeError) as error:
            unreadable.append({"run": run.name, "error": f"{type(error).__name__}: {error}"})
    return verdicts, incomplete, unreadable


def list_workspace(base: Path) -> tuple[list, bool]:
    files, capped = [], False
    if not base.is_dir():
        return files, capped
    for folder, dirs, names in os.walk(base):  # symlinked directories are not followed
        dirs.sort()
        for name in sorted(names):
            path = Path(folder) / name
            if path.is_symlink() and not inside(path, base):
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            if not path.is_file():
                continue
            if len(files) >= LIST_LIMIT:
                return files, True
            files.append({"path": path.relative_to(base).as_posix(), "size": info.st_size,
                          "mtime": info.st_mtime})
    return files, capped


def number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def program_at(records: list, live_seconds: float) -> dict | None:
    """The program as of the last journal record given, like program.py status (read-only)."""
    frozen = next((r for r in reversed(records) if r.get("kind") == "freeze"), None)
    if frozen is None:
        return None
    roadmap = frozen.get("roadmap") if isinstance(frozen.get("roadmap"), dict) else {}
    budget = number(roadmap.get("budget_seconds"))
    spent = live_seconds
    by_epic: dict[str, list] = {}
    for record in records:
        if record.get("kind") == "spend":
            spent += number(record.get("seconds"))
        elif record.get("kind") == "archive":
            spent += number(record.get("active_seconds"))
        if isinstance(record.get("epic"), str):
            by_epic.setdefault(record["epic"], []).append(record)
    epics = []
    for epic in roadmap.get("epics") or []:
        if not isinstance(epic, dict):
            continue
        key = str(epic.get("id"))
        entry = {"id": key, "title": epic.get("title"), "mode": epic.get("mode", "human-gate"),
                 "needs": epic.get("needs") or [], "phase": "pending", "round": 1, "reviews": 0,
                 "worker_seconds": 0.0}
        for record in by_epic.get(key, []):
            kind = record.get("kind")
            if kind in PHASES:
                entry["phase"] = kind
            if kind == "start":
                entry["branch"] = record.get("branch")
            elif kind == "certified":
                entry["revision"] = record.get("revision")
            elif kind == "publish":
                entry["url"] = record.get("url")
            elif kind == "review":
                entry["reviews"] += 1
                entry["round"] += 0 if record.get("approved") else 1
            elif kind == "spend":
                entry["worker_seconds"] += number(record.get("seconds"))
            elif kind == "archive":
                for field in ("finished", "first_pass", "first_pass_rate", "active_seconds"):
                    entry[field] = record.get(field)
        epics.append(entry)
    stop = next((r for r in reversed(records) if r.get("kind") in ("stop", "complete")), None)
    start = next((r for r in reversed(records) if r.get("kind") == "start"), None)
    last = records[-1]
    return {"name": roadmap.get("program"), "budget_seconds": budget,
            "spent_seconds": round(spent, 3), "remaining_seconds": round(max(0.0, budget - spent), 3),
            "epics": epics, "current": start.get("epic") if start else None,
            "last_stop": {key: stop.get(key) for key in ("kind", "epic", "action", "reason", "t")}
            if stop else None,
            "stopped": last.get("kind") in ("stop", "complete"),
            "complete": last.get("kind") == "complete"}


def scopes_of(base: Path) -> list[str]:
    """`live` (the workspace itself) and every archived epic state under program/."""
    scopes, program = ["live"], base / "program"
    if program.is_dir() and not program.is_symlink():
        scopes += [path.name for path in sorted(program.iterdir())
                   if SCOPE.fullmatch(path.name) and not path.is_symlink()
                   and (path / "state").is_dir()]
    return scopes


class Sources:
    """Everything the viewer shows, read once; per-scope files are parsed on first use."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.base = self.root / WORKSPACE
        collected = traces.collect(self.root)
        self.events, self.faults = collected["events"], collected["faults"]
        self.program = collected["program"]
        self.event_times = [event["t"] for event in self.events]
        self.program_times = effective_times(record.get("at_ms") for record in self.program)
        for record, t in zip(self.program, self.program_times):
            record["t"] = t
        self.scopes = scopes_of(self.base)
        self.verdicts = read_verdicts(self.base)
        self.files = list_workspace(self.base)
        self.parsed, self.cursors, self.decision_rows = {}, {}, {}

    def folder(self, scope: str) -> Path:
        return self.base if scope == "live" else self.base / "program" / scope / "state"

    def ledger(self, scope: str) -> dict:
        if scope not in self.parsed:
            self.parsed[scope] = parse_ledger(self.folder(scope) / "evolution.jsonl")
            self.cursors[scope] = LedgerCursor(self.parsed[scope])
        return self.parsed[scope]

    def decisions(self, scope: str) -> dict:
        if scope not in self.decision_rows:
            self.decision_rows[scope] = read_decisions(self.folder(scope) / "decisions.tsv")
        return self.decision_rows[scope]

    def scope_at(self, records: list) -> str:
        """The epic in progress at that point, from its archive if it has one by now."""
        start = next((r for r in reversed(records) if r.get("kind") == "start"), None)
        epic = start.get("epic") if start else None
        return epic if epic in self.scopes else "live"

    def replay(self, scope: str, at: int | None) -> dict:
        parsed = self.ledger(scope)
        count = len(parsed["times"]) if at is None else bisect.bisect_right(parsed["times"], at)
        return self.cursors[scope].report(count, at)

    def frames(self) -> list[int]:
        times = set(self.event_times) | set(self.program_times)
        for scope in self.scopes:
            times.update(self.ledger(scope)["times"])
            times.update(self.decisions(scope)["times"])
        times.discard(0)
        ordered = sorted(times)
        if len(ordered) > FRAME_LIMIT:
            step = (len(ordered) - 1) / (FRAME_LIMIT - 1)
            ordered = sorted({ordered[round(index * step)] for index in range(FRAME_LIMIT)})
        return ordered


def marks_of(events: list) -> list[dict]:
    """Points worth a tick on the replay scrubber."""
    marks = []
    for event in events:
        if event["event"] in ("gate.result", "human.needed") or event.get("kind") == "epic-start":
            marks.append({"t": event["t"], "event": event["event"], "kind": event.get("kind"),
                          "outcome": event.get("outcome"), "item": event.get("item"),
                          "from": event["from"], "summary": event.get("summary")})
    return marks[-MARK_LIMIT:]


def open_waits(events: list) -> list[dict]:
    """Hook notifications (a CLI waiting for a person) with nothing after them in that run."""
    last: dict = {}
    for event in events:
        last[event.get("run_id")] = event
    return [event for event in last.values() if event["event"] == "human.needed"
            and event.get("source") not in ("program", "runner", "ledger")]


def state_at(src: Sources, at: int | None = None, scope: str | None = None) -> dict:
    """The viewer state live (at=None) or as it was at epoch milliseconds `at`."""
    if scope not in (None, "auto") and scope not in src.scopes:
        raise ValueError(f"unknown scope: {scope}")

    def upto(times: list) -> int:
        return len(times) if at is None else bisect.bisect_right(times, at)

    records = src.program[:upto(src.program_times)]
    auto = src.scope_at(records)
    chosen = auto if scope in (None, "auto") else scope
    replay = src.replay(chosen, at)
    status = replay["status"]
    state = {
        "ledger": status,
        "next": replay["next"],
        "events": replay["events"],
        "ledger_warning": replay["ledger_warning"],
        "ledger_error": replay["ledger_error"],
        "limits": {"max_failures": evolution.MAX_FAILURES, "routes": list(evolution.ROUTES),
                   "brief_limit": evolution.BRIEF_LIMIT},
        "roles": status.get("roles"),
        "briefs": status.get("briefs"),
        "unattributed": status.get("unattributed"),
    }
    trail = src.decisions(chosen)
    state["decisions"] = decisions_upto(trail["rows"][:upto(trail["times"])])
    state["decisions_error"] = trail["error"]
    verdicts, incomplete, unreadable = src.verdicts
    state["verdicts"], state["incomplete_runs"], state["unreadable_verdicts"] = verdicts, incomplete, unreadable
    state["files"], state["files_capped"] = src.files

    archived = {r.get("epic") for r in records if r.get("kind") == "archive"}
    current = status if chosen == auto else src.replay(auto, at)["status"]
    live_seconds = 0.0 if auto in archived else number((current.get("session") or {}).get("active_seconds"))
    state["program"] = program_at(records, live_seconds) if records else None
    events = src.events[:upto(src.event_times)]
    state["timeline"] = events[-TIMELINE_LIMIT:]
    state["team"] = traces.team(events)
    frames = src.frames()
    state["span"] = {"start": frames[0], "end": frames[-1]} if frames else None
    state["marks"] = marks_of(src.events)
    state["trace_faults"] = src.faults[:50]
    state["scope"], state["scopes"], state["at"], state["now"] = chosen, src.scopes, at, now_ms()

    attention = []
    nxt = state["next"]
    if nxt:
        attention += [{"kind": "paused", "item": key, "detail": status["items"][key]["reason"]}
                      for key in nxt["paused"]]
        attention += [{"kind": "escalated", "item": key, "detail": status["items"][key]["evidence"]}
                      for key in nxt["escalated"]]
        attention += [{"kind": "approval", "item": gate, "detail": "pending approval"}
                      for gate in nxt["pending_approvals"]]
        epic = chosen if chosen != "live" else (state["program"] or {}).get("current")
        certified = any(r.get("kind") == "certified" and r.get("epic") == epic for r in records)
        if nxt.get("certification") == "not_checked" and nxt["worklist_complete"] and not certified:
            attention.append({"kind": "audit", "item": "",
                              "detail": "Worklist complete. Check the current independent audit for certification."})
    else:
        for key, item in status["items"].items():
            if item["action"] == "paused":
                attention.append({"kind": "paused", "item": key, "detail": item["reason"]})
            elif item["action"] == "escalate":
                attention.append({"kind": "escalated", "item": key, "detail": item["evidence"]})
    if replay["ledger_error"]:
        err = replay["ledger_error"]
        attention.append({"kind": "ledger_error", "item": f"line {err['line']}", "detail": err["message"]})
    if replay["ledger_warning"]:
        attention.append({"kind": "ledger_warning", "item": "", "detail": replay["ledger_warning"]})
    if state["decisions_error"]:
        attention.append({"kind": "decisions_error", "item": "", "detail": state["decisions_error"]})
    last = records[-1] if records else None
    if last and last.get("kind") == "stop" and last.get("action") in traces.OWNER_STOPS:
        attention.append({"kind": "program", "item": last.get("epic") or "",
                          "detail": f"{last.get('action')}: {last.get('reason')}"})
    attention += [{"kind": "waiting", "item": wait["from"], "detail": wait.get("summary") or ""}
                  for wait in open_waits(events)]
    if src.faults:
        first = src.faults[0]
        attention.append({"kind": "trace_fault", "item": f"{len(src.faults)} problem(s)",
                          "detail": f"{first['src']} line {first['line']}: {first['message']}"})
    state["attention"] = attention
    return redact_value(state)


def build_state(root: Path, at: int | None = None, scope: str | None = None) -> dict:
    return state_at(Sources(root), at, scope)


def replay_bundle(src: Sources) -> dict:
    """Every replay frame, with identical sections stored once, plus the events to scrub."""
    frames, sections, seen, index, keys = src.frames(), [], {}, [], []
    for at in frames:
        state = state_at(src, at)
        team = state["team"]
        state["team"] = {"agents": team["agents"], "edges": team["edges"]}
        for key in STATIC + ("timeline", "now"):
            state.pop(key, None)
        keys = keys or sorted(state)
        row = []
        for key in keys:
            blob = json.dumps(state.get(key), sort_keys=True)
            if blob not in seen:
                seen[blob] = len(sections)
                sections.append(state.get(key))
            row.append(seen[blob])
        index.append(row)
    final = state_at(src)
    full = traces.team(src.events)
    return redact_value({"v": 1, "frames": frames, "keys": keys, "sections": sections,
                         "index": index, "static": {key: final[key] for key in STATIC},
                         "events": src.events[-EVENT_LIMIT:], "spans": full["spans"],
                         "points": full["points"], "generated": final["now"]})


def resolve_file(root: Path, rel: str) -> Path:
    """Resolve a request path inside _workspace/ or raise ValueError."""
    if not rel or "\0" in rel or Path(rel).is_absolute() or rel.startswith(("/", "\\")):
        raise ValueError("invalid path")
    base = (Path(root) / WORKSPACE).resolve()
    target = (base / rel).resolve()
    if target == base or not inside(target, base) or not target.is_file():
        raise ValueError("not found")
    return target


def read_file(root: Path, rel: str) -> dict:
    target = resolve_file(root, rel)
    with target.open("rb") as stream:
        data = stream.read(FILE_LIMIT + 1)
    truncated = len(data) > FILE_LIMIT
    data = data[:FILE_LIMIT]
    if b"\0" in data:
        raise ValueError("binary file")
    text = data.decode("utf-8", errors="replace")
    if truncated:
        text += f"\n[truncated at {FILE_LIMIT // 1024} KiB]\n"
    return {"path": rel, "truncated": truncated, "content": redact(text)}


def signature(root: Path) -> tuple:
    base = Path(root) / WORKSPACE
    files, _ = list_workspace(base)
    extra = []
    named = ["evolution.jsonl", "decisions.tsv", "program/journal.jsonl", "runner/journal.jsonl"]
    named += sorted(p.relative_to(base).as_posix() for p in base.glob("evaluations/*/benchmark.json"))
    named += [p.relative_to(base).as_posix() for p in traces.shard_files(base)]
    for name in named:  # watched explicitly so the listing cap cannot hide them
        try:
            info = (base / name).stat()
            extra.append((name, info.st_size, info.st_mtime_ns))
        except OSError:
            extra.append((name, None, None))
    return tuple((f["path"], f["size"], f["mtime"]) for f in files), tuple(extra)


def page(bundle: dict | None = None) -> str:
    """The viewer page; with a bundle it is a self-contained offline replay."""
    if bundle is None:
        return PAGE.replace(CSP_SLOT, "").replace(BUNDLE_SLOT, "")
    packed = base64.b64encode(gzip.compress(json.dumps(bundle).encode("utf-8"), mtime=0))
    meta = f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
    return PAGE.replace(CSP_SLOT, meta).replace(BUNDLE_SLOT, packed.decode("ascii"))


def export(root: Path, out: Path, force: bool = False) -> Path:
    root, out = Path(root), Path(out)
    workspace = root / WORKSPACE
    if inside(out.parent, workspace) or inside(out, workspace):
        raise ValueError("write the export outside _workspace/: the viewer never writes there")
    if os.path.lexists(out) and not force:
        raise FileExistsError(f"{out} exists; pass --force to replace it")
    text = page(replay_bundle(Sources(root)))
    handle, temp = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=out.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temp, out)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "harness-viewer"

    def log_message(self, format, *args):  # noqa: A002 - silent: no logging, no writes
        pass

    def reply(self, code: int, body: bytes, kind: str, encoding: str | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if encoding:
            self.send_header("Content-Encoding", encoding)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP + "; connect-src 'self'")
        self.end_headers()
        self.wfile.write(body)

    def json(self, payload, code: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        if len(body) > 64 * 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            return self.reply(code, gzip.compress(body, mtime=0), "application/json; charset=utf-8", "gzip")
        self.reply(code, body, "application/json; charset=utf-8")

    def missing(self) -> None:
        self.reply(404, b"not found", "text/plain; charset=utf-8")

    def invalid(self, message: str) -> None:
        self.reply(400, message.encode("utf-8"), "text/plain; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in (HOST, "localhost"):  # blocks DNS-rebinding requests
            return self.missing()
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path == "/":
            self.reply(200, page().encode("utf-8"), "text/html; charset=utf-8")
        elif url.path == "/api/state":
            at, scope = query.get("at", [""])[0], query.get("scope", [""])[0] or None
            if at and not at.isdigit():
                return self.invalid("at must be epoch milliseconds")
            try:
                self.json(self.server.state(int(at) if at else None, scope))
            except ValueError as error:
                self.invalid(str(error))
        elif url.path == "/api/replay":
            self.json(self.server.replay())
        elif url.path == "/api/file":
            try:
                self.json(read_file(self.server.root, query.get("path", [""])[0]))
            except (ValueError, OSError):
                self.missing()
        elif url.path == "/events":
            self.stream()
        else:
            self.missing()

    def stream(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        last, beat = None, time.monotonic()
        try:
            while not self.server.stopping.is_set():
                current = signature(self.server.root)
                if current != last:
                    last = current
                    state = self.server.state(None, None, current)
                    self.wfile.write(b"event: state\ndata: " + json.dumps(state).encode("utf-8") + b"\n\n")
                    self.wfile.flush()
                    beat = time.monotonic()
                elif time.monotonic() - beat >= HEARTBEAT_SECONDS:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    beat = time.monotonic()
                self.server.stopping.wait(POLL_SECONDS)
        except (BrokenPipeError, ConnectionError, OSError):
            pass

    def refuse(self) -> None:
        self.reply(405, b"read-only", "text/plain; charset=utf-8")

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = refuse  # noqa: N815


class Viewer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, root: Path, port: int):
        super().__init__((HOST, port), Handler)
        self.root = Path(root)
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.cache: tuple | None = None  # (signature, Sources, replay bundle or None)

    def sources(self, sig: tuple | None = None) -> Sources:
        """Call with the lock held: sources are re-read only when the workspace changed."""
        sig = signature(self.root) if sig is None else sig
        if self.cache is None or self.cache[0] != sig:
            self.cache = (sig, Sources(self.root), None)
        return self.cache[1]

    def state(self, at: int | None = None, scope: str | None = None, sig: tuple | None = None) -> dict:
        with self.lock:
            return state_at(self.sources(sig), at, scope)

    def replay(self) -> dict:
        with self.lock:
            src = self.sources()
            if self.cache[2] is None:
                self.cache = (self.cache[0], src, replay_bundle(src))
            return self.cache[2]


def make_server(root: Path, port: int = 8765) -> Viewer:
    return Viewer(root, port)


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<!--HARNESS_CSP-->
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="referrer" content="no-referrer">
<title>Harness viewer</title>
<script>try{var t=localStorage.getItem("hk-theme");if(t==="light"||t==="dark")document.documentElement.setAttribute("data-theme",t)}catch(e){}</script>
<style>
:root{color-scheme:light;
--page:#f9f9f7;--surface:#fcfcfb;--surface-2:#f0efec;--ink:#0b0b0b;--ink-2:#52514e;--muted:#6c6a64;--grid:#e1e0d9;--line:#d6d5cd;--edge:#a9a79e;
--ok:#11704f;--warn:#885b00;--bad:#ae3a0b;--info:#1e61b4;--vio:#4a3aa7;
--ok-bg:rgba(27,175,122,.12);--warn-bg:rgba(237,161,0,.15);--bad-bg:rgba(235,104,52,.13);--info-bg:rgba(42,120,214,.11);--vio-bg:rgba(74,58,167,.1);
--blue:#2a78d6;--green:#1baf7a;--amber:#eda100;--orange:#eb6834;--pink:#e87ba4;--violet:#4a3aa7;
--shadow:0 1px 2px rgba(20,20,16,.04),0 10px 30px -18px rgba(20,20,16,.2);--veil:rgba(12,12,10,.38);
--radius:14px;--sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace}
:root[data-theme=dark]{color-scheme:dark;
--page:#0d0d0d;--surface:#1a1a19;--surface-2:#242422;--ink:#fff;--ink-2:#c3c2b7;--muted:#98968f;--grid:#2c2c2a;--line:#3a3a37;--edge:#5f5e58;
--ok:#3ccf91;--warn:#f2b52a;--bad:#ff8a5c;--info:#6aa8f0;--vio:#9e94ec;--violet:#9085e9;
--ok-bg:rgba(60,207,145,.14);--warn-bg:rgba(242,181,42,.14);--bad-bg:rgba(255,138,92,.14);--info-bg:rgba(106,168,240,.14);--vio-bg:rgba(144,133,233,.16);
--shadow:0 1px 2px rgba(0,0,0,.5),0 12px 32px -18px rgba(0,0,0,.75);--veil:rgba(0,0,0,.55)}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){color-scheme:dark;
--page:#0d0d0d;--surface:#1a1a19;--surface-2:#242422;--ink:#fff;--ink-2:#c3c2b7;--muted:#98968f;--grid:#2c2c2a;--line:#3a3a37;--edge:#5f5e58;
--ok:#3ccf91;--warn:#f2b52a;--bad:#ff8a5c;--info:#6aa8f0;--vio:#9e94ec;--violet:#9085e9;
--ok-bg:rgba(60,207,145,.14);--warn-bg:rgba(242,181,42,.14);--bad-bg:rgba(255,138,92,.14);--info-bg:rgba(106,168,240,.14);--vio-bg:rgba(144,133,233,.16);
--shadow:0 1px 2px rgba(0,0,0,.5),0 12px 32px -18px rgba(0,0,0,.75);--veil:rgba(0,0,0,.55)}}
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
body{margin:0;background:var(--page);color:var(--ink);font:14px/1.5 var(--sans);font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased}
body.locked{overflow:hidden}
body::before{content:"";position:fixed;inset:0 0 auto 0;height:4px;z-index:30;background:linear-gradient(90deg,var(--blue),var(--violet) 38%,var(--pink) 70%,var(--orange))}
a{color:var(--info)}
code{font-family:var(--mono);font-size:.92em}
button,input,select{font:inherit;color:inherit}
:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
[hidden]{display:none!important}
.sr{position:absolute!important;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);clip-path:inset(50%);white-space:nowrap}
.skip{position:absolute;left:12px;top:-60px;z-index:60;background:var(--surface);color:var(--ink);padding:8px 14px;border-radius:10px;border:1px solid var(--line)}
.skip:focus{top:12px}
.shell{max-width:1500px;margin:0 auto;padding-left:clamp(14px,3vw,32px);padding-right:clamp(14px,3vw,32px)}
.muted{color:var(--muted)}.small{font-size:12.5px}
.ico{width:16px;height:16px;flex:none}
.bar{position:sticky;top:0;z-index:20;background:var(--page);background:color-mix(in srgb,var(--page) 84%,transparent);-webkit-backdrop-filter:saturate(1.4) blur(12px);backdrop-filter:saturate(1.4) blur(12px);border-bottom:1px solid var(--grid)}
.bar-in{display:flex;align-items:center;gap:12px;flex-wrap:wrap;min-height:62px;padding-top:9px;padding-bottom:9px}
.brand{display:flex;align-items:center;gap:10px;font-weight:720;letter-spacing:-.01em;font-size:15px;white-space:nowrap}
.brand svg{width:30px;height:30px;flex:none}
.pill{display:inline-flex;align-items:center;gap:7px;height:28px;padding:0 11px;border-radius:999px;border:1px solid var(--line);background:var(--surface);font-size:12px;font-weight:650;color:var(--ink-2);white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--muted);flex:none}
.pill[data-mode=live] .dot{background:var(--green);animation:pulse 2s ease-out infinite}
.pill[data-mode=polling] .dot{background:var(--green)}
.pill[data-mode=replay] .dot{background:var(--blue)}
.pill[data-mode=export] .dot{background:var(--violet)}
.pill[data-mode=reconnecting] .dot{background:var(--amber)}
.pill[data-mode=offline] .dot{background:var(--orange)}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(27,175,122,.55)}70%{box-shadow:0 0 0 7px rgba(27,175,122,0)}100%{box-shadow:0 0 0 0 rgba(27,175,122,0)}}
.tools{margin-left:auto;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
select,.btn{height:34px;border-radius:9px;border:1px solid var(--line);background:var(--surface);color:var(--ink);padding:0 10px;font-size:13px}
select{padding-right:6px;max-width:220px;cursor:pointer}
select:disabled{opacity:.55;cursor:not-allowed}
.btn{display:inline-flex;align-items:center;gap:7px;cursor:pointer;font-weight:620;white-space:nowrap}
.btn:hover,select:hover:not(:disabled){background:var(--surface-2)}
.btn:disabled{opacity:.5;cursor:default}
.btn[aria-pressed=true]{border-color:var(--blue);color:var(--info)}
.seg{display:inline-flex;gap:2px;border:1px solid var(--line);border-radius:9px;padding:2px;background:var(--surface)}
.seg button{border:0;background:transparent;color:var(--muted);height:28px;width:32px;border-radius:7px;display:grid;place-items:center;cursor:pointer}
.seg button:hover{color:var(--ink)}
.seg button[aria-pressed=true]{background:var(--surface-2);color:var(--ink);box-shadow:inset 0 0 0 1px var(--line)}
.hero{padding:30px 0 20px}
.eyebrow,.label,h2{font-size:11px;letter-spacing:.16em;text-transform:uppercase;font-weight:720;color:var(--muted);margin:0}
h1{font-size:clamp(28px,4vw,54px);line-height:1.04;letter-spacing:-.035em;margin:8px 0 0;font-weight:780;overflow-wrap:anywhere}
.lede{color:var(--ink-2);font-size:clamp(14px,1.3vw,16.5px);margin:10px 0 0;max-width:90ch}
.attention{display:flex;gap:12px;align-items:flex-start;border-radius:var(--radius);padding:13px 16px;margin-bottom:16px;border:1px solid transparent}
.attention[data-tone=ok]{background:var(--ok-bg);color:var(--ink)}
.attention[data-tone=ok] .att-ic{color:var(--ok)}
.attention[data-tone=warn]{background:var(--warn-bg);border-color:rgba(237,161,0,.35)}
.attention[data-tone=warn] .att-ic{color:var(--warn)}
.attention[data-tone=bad]{background:var(--bad-bg);border-color:rgba(235,104,52,.4)}
.attention[data-tone=bad] .att-ic{color:var(--bad)}
.att-ic{display:grid;place-items:center;padding-top:2px}
.att-ic .ico{width:18px;height:18px}
.attention ul{list-style:none;margin:6px 0 0;padding:0;display:grid;gap:6px}
.attention li{display:flex;flex-wrap:wrap;gap:6px;align-items:baseline;overflow-wrap:anywhere}
.kpis{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:14px;margin-bottom:16px}
.kpi{position:relative;overflow:hidden;background:var(--surface);border:1px solid var(--grid);border-radius:var(--radius);padding:16px 16px 14px;box-shadow:var(--shadow);min-width:0}
.kpi::before{content:"";position:absolute;inset:0 0 auto 0;height:3px;background:var(--accent,var(--blue))}
.kpi .value{font-size:clamp(24px,3vw,38px);font-weight:780;letter-spacing:-.03em;line-height:1.1;margin:8px 0 3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi .sub{color:var(--ink-2);font-size:12.5px;min-height:1.5em;overflow-wrap:anywhere}
.meter{height:6px;border-radius:99px;background:var(--surface-2);overflow:hidden;margin-top:12px}
.meter>i{display:block;height:100%;border-radius:inherit;background:var(--accent,var(--blue));transition:width .45s ease}
.card{background:var(--surface);border:1px solid var(--grid);border-radius:var(--radius);padding:18px;box-shadow:var(--shadow);min-width:0}
.card-h{display:flex;align-items:baseline;justify-content:space-between;gap:6px 12px;flex-wrap:wrap;margin-bottom:12px}
.card-h .sub{color:var(--muted);font-size:12.5px}
.grid{display:grid;gap:16px;margin-bottom:16px}
.g-team{grid-template-columns:minmax(0,1.8fr) minmax(0,1fr)}
.g-time{grid-template-columns:minmax(0,1.35fr) minmax(0,.65fr)}
.g-two{grid-template-columns:repeat(2,minmax(0,1fr))}
.g-two:has(>[hidden]){grid-template-columns:minmax(0,1fr)}
.playback{margin-bottom:16px;padding:14px 18px 12px}
.pb-row{display:flex;align-items:center;gap:10px 14px;flex-wrap:wrap}
.pb-ctrl{display:flex;gap:6px;align-items:center}
.icon-btn{width:36px;height:36px;display:grid;place-items:center;border-radius:10px;border:1px solid var(--line);background:var(--surface);color:var(--ink);cursor:pointer;padding:0}
.icon-btn:hover:not(:disabled){background:var(--surface-2)}
.icon-btn:disabled{opacity:.45;cursor:default}
.icon-btn.primary{background:var(--ink);color:var(--page);border-color:var(--ink)}
.icon-btn.primary:hover:not(:disabled){background:var(--ink);opacity:.88}
.pb-time{display:flex;flex-direction:column;line-height:1.3;min-width:0;flex:1 1 220px}
.pb-time strong{font-size:15px;letter-spacing:-.01em}
.pb-time span{font-size:12.5px;color:var(--muted)}
.busy .pb-time strong::after{content:" · loading…";color:var(--muted);font-weight:500}
.track{position:relative;margin-top:10px}
.marks{position:relative;height:14px}
.mark{position:absolute;top:3px;width:3px;height:10px;border-radius:2px;transform:translateX(-50%);background:var(--muted);cursor:pointer;opacity:.85}
.mark:hover{opacity:1;transform:translateX(-50%) scaleY(1.3)}
.mark.ok{background:var(--green)}.mark.bad{background:var(--orange)}.mark.warn{background:var(--amber)}.mark.info{background:var(--blue)}
.mark.epic{background:var(--violet);height:14px;top:0;width:2px}
input[type=range]{-webkit-appearance:none;appearance:none;display:block;width:100%;height:26px;margin:0;background:transparent;cursor:pointer}
input[type=range]:disabled{cursor:default;opacity:.5}
input[type=range]::-webkit-slider-runnable-track{height:6px;border-radius:99px;background:linear-gradient(90deg,var(--blue) var(--pct,100%),var(--surface-2) var(--pct,100%))}
input[type=range]::-moz-range-track{height:6px;border-radius:99px;background:var(--surface-2)}
input[type=range]::-moz-range-progress{height:6px;border-radius:99px;background:var(--blue)}
input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;appearance:none;width:16px;height:16px;margin-top:-5px;border-radius:50%;background:var(--surface);border:2px solid var(--blue);box-shadow:0 1px 3px rgba(0,0,0,.3)}
input[type=range]::-moz-range-thumb{width:12px;height:12px;border-radius:50%;background:var(--surface);border:2px solid var(--blue)}
.legend{display:flex;flex-wrap:wrap;gap:4px 14px;margin-top:8px;font-size:12px;color:var(--muted)}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{width:9px;height:9px;border-radius:2px;display:inline-block;background:var(--muted)}
.legend i.ok{background:var(--green)}.legend i.bad{background:var(--orange)}.legend i.warn{background:var(--amber)}.legend i.epic{background:var(--violet)}.legend i.info{background:var(--blue)}
.team-card{display:flex;flex-direction:column}
.graph{position:relative;min-height:120px;flex:1 1 auto;display:flex;flex-direction:column;justify-content:center}
.graph svg{display:block;width:100%;height:auto}
.edge{fill:none;stroke:var(--edge);stroke-linecap:round;transition:opacity .2s}
.edge.hot{stroke:var(--blue);stroke-dasharray:5 6;animation:flow 1.1s linear infinite}
.edge.dim{opacity:.18}
.edge.lit{stroke:var(--violet)}
@keyframes flow{to{stroke-dashoffset:-22}}
.arrow{fill:var(--edge)}.arrow.hot{fill:var(--blue)}.arrow.lit{fill:var(--violet)}
.node{cursor:pointer;outline:none}
.node rect{fill:var(--surface);stroke:var(--line);stroke-width:1.2;transition:stroke .2s}
.node:hover rect{stroke:var(--muted)}
.node.active rect{stroke:var(--green)}.node.waiting rect{stroke:var(--amber)}.node.failed rect{stroke:var(--orange)}
.node.sel rect,.node:focus-visible rect{stroke:var(--blue);stroke-width:2.2}
.node.dim{opacity:.45}
.node .nm{font-size:12.5px;font-weight:700;fill:var(--ink)}
.node .st{font-size:10.5px;fill:var(--muted)}
.node .cnt{font-size:10.5px;fill:var(--muted);text-anchor:end}
.glyph{--c:var(--muted)}
.glyph circle{fill:var(--c)}
.glyph .mk{fill:none;stroke:#fff;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.glyph .hollow{fill:none;stroke:var(--muted);stroke-width:1.6}
.glyph.active{--c:var(--green)}.glyph.done{--c:var(--blue)}.glyph.failed{--c:var(--orange)}.glyph.waiting{--c:var(--amber)}
.glyph .ring{fill:none;stroke:var(--green);stroke-width:2;opacity:.5;transform-box:fill-box;transform-origin:center;animation:ring 1.8s ease-out infinite}
@keyframes ring{from{transform:scale(.6);opacity:.6}to{transform:scale(1.25);opacity:0}}
.team-list{margin-top:10px;font-size:13px}
.team-list summary{cursor:pointer;color:var(--ink-2);font-weight:600;padding:4px 0}
.team-list ul{list-style:none;margin:8px 0 0;padding:0;display:grid;gap:6px}
.agent-row{display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px;width:100%;text-align:left;border:1px solid var(--grid);background:var(--surface);border-radius:10px;padding:8px 10px;cursor:pointer}
.agent-row[aria-pressed=true]{border-color:var(--blue)}
.agent-row .muted{flex-basis:100%;font-size:12px}
.badge{display:inline-flex;align-items:center;gap:5px;padding:1px 8px;border-radius:99px;font-size:11.5px;font-weight:650;line-height:1.6;background:var(--surface-2);color:var(--ink-2);white-space:nowrap;vertical-align:baseline}
.badge.ok{background:var(--ok-bg);color:var(--ok)}.badge.warn{background:var(--warn-bg);color:var(--warn)}
.badge.bad{background:var(--bad-bg);color:var(--bad)}.badge.info{background:var(--info-bg);color:var(--info)}.badge.vio{background:var(--vio-bg);color:var(--vio)}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}
.chip{display:inline-flex;align-items:center;gap:6px;height:28px;padding:0 10px;border-radius:99px;border:1px solid var(--line);background:var(--surface);color:var(--ink-2);font-size:12px;font-weight:620;cursor:pointer}
.chip:hover{background:var(--surface-2)}
.chip[aria-pressed=true]{background:var(--ink);color:var(--page);border-color:var(--ink)}
.chip .n{opacity:.7;font-weight:500}
.chip .ico{width:13px;height:13px}
.feed{max-height:560px;overflow:auto;border:1px solid var(--grid);border-radius:11px;overscroll-behavior:contain}
.group h3{position:sticky;top:0;z-index:1;margin:0;padding:6px 12px;background:var(--surface-2);font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--ink-2);border-bottom:1px solid var(--grid)}
.group ul{list-style:none;margin:0;padding:0}
.ev{display:grid;grid-template-columns:24px minmax(0,1fr);gap:10px;padding:9px 12px;border-bottom:1px solid var(--grid)}
.ev-ic{width:24px;height:24px;border-radius:8px;display:grid;place-items:center;background:var(--surface-2);color:var(--ink-2)}
.ev-ic .ico{width:14px;height:14px}
.ev-ic.ok{background:var(--ok-bg);color:var(--ok)}.ev-ic.warn{background:var(--warn-bg);color:var(--warn)}.ev-ic.bad{background:var(--bad-bg);color:var(--bad)}.ev-ic.info{background:var(--info-bg);color:var(--info)}
.ev-head{display:flex;flex-wrap:wrap;gap:4px 6px;align-items:baseline;font-size:13px}
.ev-head .to{color:var(--muted)}
.ev-head time{margin-left:auto;color:var(--muted);font-size:11.5px;white-space:nowrap}
.ev-sum{color:var(--ink-2);font-size:13px;margin-top:2px;overflow-wrap:anywhere}
.ev-meta{color:var(--muted);font-size:11.5px;margin-top:2px;overflow-wrap:anywhere}
.lanes{overflow-x:auto;border:1px solid var(--grid);border-radius:11px}
.lanes svg{display:block}
.lane-bg{fill:var(--surface-2);opacity:.55}
.lane-label{font-size:11.5px;font-weight:620;fill:var(--ink-2);cursor:pointer}
.lane-label.sel{fill:var(--info)}
.tick line{stroke:var(--grid)}.tick text{font-size:10px;fill:var(--muted)}
.sbar{fill:var(--muted)}.sbar.active{fill:var(--green)}.sbar.done{fill:var(--blue)}.sbar.failed{fill:var(--orange)}.sbar.waiting{fill:var(--amber)}
.sbar.open{opacity:.75}
.pt{stroke:var(--surface);stroke-width:1.5;fill:var(--muted)}
.pt.ok{fill:var(--green)}.pt.bad{fill:var(--orange)}.pt.warn{fill:var(--amber)}.pt.info{fill:var(--blue)}
.epic-line{stroke:var(--violet);stroke-dasharray:3 4;stroke-width:1.2}
.epic-tag{font-size:10px;font-weight:700;fill:var(--vio)}
.cursor{stroke:var(--ink);stroke-width:1.5}
.cursor-tag{font-size:10px;font-weight:700;fill:var(--ink)}
.empty{color:var(--muted);margin:8px 0;font-size:13px}
.empty.bad{color:var(--bad)}
.tw{overflow:auto;max-height:440px;border:1px solid var(--grid);border-radius:11px}
table{border-collapse:separate;border-spacing:0;width:100%;font-size:13px}
th{position:sticky;top:0;z-index:1;background:var(--surface-2);text-align:left;font-size:10.5px;letter-spacing:.09em;text-transform:uppercase;color:var(--muted);font-weight:720;padding:8px 10px;border-bottom:1px solid var(--grid);vertical-align:bottom}
td{padding:8px 10px;border-bottom:1px solid var(--grid);vertical-align:top;overflow-wrap:break-word}
td.nw{white-space:nowrap;overflow-wrap:normal}
td.wide{min-width:12em}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover td{background:var(--surface-2)}
tr.sup td{text-decoration:line-through;opacity:.6}
tr.bad td:first-child{box-shadow:inset 3px 0 0 var(--orange)}
tr.warn td:first-child{box-shadow:inset 3px 0 0 var(--amber)}
tr.ok td:first-child{box-shadow:inset 3px 0 0 var(--green)}
.linkish{border:0;background:none;padding:0;color:var(--info);cursor:pointer;text-align:left;text-decoration:underline;text-underline-offset:2px;font-family:var(--mono);font-size:12.5px;overflow-wrap:anywhere}
.summary{display:flex;align-items:center;gap:14px;margin-bottom:4px}
.summary .big{font-size:30px;font-weight:780;letter-spacing:-.03em;line-height:1}
.sub-h{font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:var(--muted);margin:16px 0 8px;font-weight:720}
.facts{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12.5px;color:var(--ink-2);margin:8px 0 12px}
.facts b{color:var(--ink);font-weight:650}
.epic-card{border:1px solid var(--grid);border-radius:12px;padding:12px 14px;margin-top:10px}
.epic-card.current{border-color:var(--blue);box-shadow:inset 3px 0 0 var(--blue)}
.epic-h{display:flex;gap:6px 8px;align-items:baseline;flex-wrap:wrap}
.epic-id{font-family:var(--mono);font-weight:700}
.steps{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:4px;list-style:none;padding:0;margin:10px 0 6px}
.steps li{font-size:10px;color:var(--muted);text-align:center;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.steps li::before{content:"";display:block;height:5px;border-radius:99px;background:var(--surface-2);margin-bottom:5px}
.steps li.done::before{background:var(--green)}
.steps li.cur::before{background:var(--blue)}
.steps li.cur{color:var(--ink);font-weight:700}
.files-h{display:flex;gap:8px;align-items:center;margin-bottom:10px}
.files-h input{flex:1;min-width:0;height:34px;border-radius:9px;border:1px solid var(--line);background:var(--surface);padding:0 10px;font-size:13px}
.drawer{position:fixed;inset:0;z-index:40;background:var(--veil);display:flex;justify-content:flex-end}
.drawer-in{width:min(760px,100%);height:100%;background:var(--surface);border-left:1px solid var(--line);display:flex;flex-direction:column;box-shadow:-20px 0 50px -20px rgba(0,0,0,.4)}
.drawer-h{display:flex;align-items:center;gap:10px;padding:14px 18px;border-bottom:1px solid var(--grid)}
.drawer-h h2{flex:1;font:600 13px/1.4 var(--mono);letter-spacing:0;text-transform:none;color:var(--ink);overflow-wrap:anywhere}
#drawer-body{flex:1;margin:0;padding:16px 18px;overflow:auto;font:12.5px/1.6 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere}
.foot{padding-top:18px;padding-bottom:32px;color:var(--muted);font-size:12px;display:flex;gap:6px 14px;flex-wrap:wrap}
@media (max-width:1200px){.g-team,.g-time{grid-template-columns:minmax(0,1fr)}.kpis{grid-template-columns:repeat(6,minmax(0,1fr))}.kpis .kpi{grid-column:span 2}.kpis .kpi:nth-child(n+4){grid-column:span 3}}
@media (max-width:900px){.g-team,.g-time,.g-two{grid-template-columns:minmax(0,1fr)}.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.kpis .kpi,.kpis .kpi:nth-child(n+4){grid-column:auto}.kpis .kpi:last-child{grid-column:1/-1}.hero{padding:22px 0 16px}}
@media (max-width:560px){.graph,.team-card>.legend{display:none}.brand .name{display:none}.btn .lbl{display:none}.card{padding:14px}.steps li{font-size:0}.steps li.cur{font-size:10px;overflow:visible;text-overflow:clip}.ev-head time{margin-left:0;flex-basis:100%}}
@media (pointer:coarse){.btn,select,.icon-btn,.chip,.files-h input{min-height:44px}.icon-btn{width:44px}.seg button{height:40px;width:40px}.mark{width:5px}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
@media print{body::before,.bar,.playback,.chips,.drawer,.skip,.files-h,.team-list{display:none!important}.card,.kpi{box-shadow:none;break-inside:avoid}.feed,.tw{max-height:none;overflow:visible}.grid{display:block}.grid>.card{margin-bottom:12px}}
</style>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="bar"><div class="shell bar-in">
  <div class="brand">
    <svg viewBox="0 0 32 32" aria-hidden="true"><defs><linearGradient id="logo-g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2a78d6"/><stop offset=".55" stop-color="#4a3aa7"/><stop offset="1" stop-color="#eb6834"/></linearGradient></defs><rect width="32" height="32" rx="9" fill="url(#logo-g)"/><path d="M10 10.5l6.5 5.5L10 21.5M16.5 16H23" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/><circle cx="10" cy="10.5" r="2.4" fill="#fff"/><circle cx="10" cy="21.5" r="2.4" fill="#fff"/><circle cx="23" cy="16" r="2.4" fill="#fff"/></svg>
    <span class="name">Agent team viewer</span>
  </div>
  <span id="mode" class="pill" data-mode="connecting" role="status"><i class="dot"></i><span>Connecting</span></span>
  <div class="tools">
    <label id="scope-box"><span class="sr">Workspace scope</span><select id="scope"></select></label>
    <div class="seg" role="group" aria-label="Colour theme">
      <button type="button" data-set-theme="system" aria-pressed="true" title="Follow the system theme"><span class="sr">System theme</span></button>
      <button type="button" data-set-theme="light" aria-pressed="false" title="Light theme"><span class="sr">Light theme</span></button>
      <button type="button" data-set-theme="dark" aria-pressed="false" title="Dark theme"><span class="sr">Dark theme</span></button>
    </div>
    <button type="button" id="alerts" class="btn" aria-pressed="false"><span class="lbl">Alerts off</span></button>
  </div>
</div></header>
<main id="main" class="shell" tabindex="-1">
  <section class="hero" id="hero" aria-labelledby="title">
    <p class="eyebrow" id="eyebrow">Evolution loop</p>
    <h1 id="title">Agent team</h1>
    <p class="lede" id="lede">Waiting for the first state…</p>
  </section>
  <div id="attention" class="attention" data-tone="ok" role="region" aria-label="Needs attention"></div>
  <section id="kpis" class="kpis" aria-label="Key figures"></section>
  <section id="playback" class="card playback" aria-label="Replay controls">
    <div class="pb-row">
      <div class="pb-ctrl">
        <button type="button" id="prev" class="icon-btn" aria-label="Previous frame"></button>
        <button type="button" id="play" class="icon-btn primary" aria-label="Play replay"></button>
        <button type="button" id="next" class="icon-btn" aria-label="Next frame"></button>
        <label><span class="sr">Replay speed</span><select id="speed"><option value="1">1×</option><option value="2">2×</option><option value="4">4×</option><option value="8">8×</option></select></label>
      </div>
      <div class="pb-time"><strong id="clock">Live</strong><span id="frameinfo"></span></div>
      <button type="button" id="golive" class="btn">Back to live</button>
    </div>
    <div class="track">
      <div id="marks" class="marks"></div>
      <input type="range" id="scrub" min="0" max="1" step="any" value="1" aria-label="Replay position">
    </div>
    <div class="legend" aria-hidden="true"><span><i class="epic"></i>epic start</span><span><i class="ok"></i>gate passed</span><span><i class="bad"></i>gate failed or blocked</span><span><i class="warn"></i>needs a person</span></div>
  </section>
  <div class="grid g-team">
    <section class="card team-card" aria-labelledby="h-team">
      <div class="card-h"><h2 id="h-team">Team</h2><span class="sub" id="team-sub"></span></div>
      <div id="graph" class="graph"></div>
      <div class="legend" aria-hidden="true"><span><i class="ok"></i>active</span><span><i class="info"></i>done</span><span><i class="bad"></i>failed</span><span><i class="warn"></i>waiting</span><span><i></i>seen</span><span>dashed blue link: used in the last 90 s</span></div>
      <details id="team-list" class="team-list"><summary>Agents as a list</summary><ul id="agents"></ul></details>
    </section>
    <section class="card" aria-labelledby="h-feed">
      <div class="card-h"><h2 id="h-feed">Discussion</h2><span class="sub" id="feed-sub"></span></div>
      <div id="chips" class="chips" role="toolbar" aria-label="Filter events"></div>
      <div id="feed" class="feed" tabindex="0" aria-label="Events, newest first"></div>
    </section>
  </div>
  <div class="grid g-time">
    <section class="card" aria-labelledby="h-lanes">
      <div class="card-h"><h2 id="h-lanes">Activity</h2><span class="sub" id="lanes-sub"></span></div>
      <div id="lanes" class="lanes"></div>
      <p id="lanes-sum" class="muted small"></p>
    </section>
    <section class="card" aria-labelledby="h-epics">
      <div class="card-h"><h2 id="h-epics">Epics &amp; budget</h2></div>
      <div id="epics"></div>
    </section>
  </div>
  <div class="grid g-two">
    <section class="card" aria-labelledby="h-work"><div class="card-h"><h2 id="h-work">Worklist</h2></div><div id="worklist"></div></section>
    <section class="card" aria-labelledby="h-items"><div class="card-h"><h2 id="h-items">Items &amp; retry budgets</h2></div><div id="items"></div></section>
  </div>
  <div class="grid g-two">
    <section class="card" aria-labelledby="h-roles"><div class="card-h"><h2 id="h-roles">Roles &amp; briefs</h2></div><div id="roles"></div></section>
    <section class="card" aria-labelledby="h-dec"><div class="card-h"><h2 id="h-dec">Decision trail</h2></div><div id="decisions"></div></section>
  </div>
  <div class="grid g-two">
    <section class="card" aria-labelledby="h-ver"><div class="card-h"><h2 id="h-ver">M1 verdicts</h2></div><div id="verdicts"></div></section>
    <section class="card" id="files-card" aria-labelledby="h-files">
      <div class="card-h"><h2 id="h-files">Workspace files</h2><span class="sub" id="files-sub"></span></div>
      <div class="files-h"><input type="search" id="file-filter" placeholder="Filter files" aria-label="Filter workspace files" autocomplete="off"></div>
      <div id="files"></div>
    </section>
  </div>
</main>
<footer class="shell foot" id="foot"><span>Read-only</span><span>127.0.0.1</span><span>Secrets redacted</span></footer>
<div id="drawer" class="drawer" hidden>
  <div class="drawer-in" role="dialog" aria-modal="true" aria-labelledby="drawer-title">
    <div class="drawer-h"><h2 id="drawer-title"></h2><button type="button" id="drawer-close" class="icon-btn" aria-label="Close file"></button></div>
    <pre id="drawer-body" tabindex="0"></pre>
  </div>
</div>
<div id="live" class="sr" role="status" aria-live="polite" aria-atomic="true"></div>
<script id="bundle" type="text/plain">__HARNESS_BUNDLE__</script>
<script>
"use strict";
const $ = id => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const PACKED = ($("bundle").textContent || "").trim();
const EXPORT = PACKED.length > 0;
const PHASES = ["start", "expand", "prepare", "certified", "archive", "publish", "merged"];
const FEED_LIMIT = 150, TIMELINE = 300, HOT_MS = 90000, FRAME_MS = 900;
const FAILED = new Set(["stalled", "timeout", "exhausted", "error", "cancelled", "failed", "killed"]);
const ATTENTION = {paused: "Paused", escalated: "Escalated", approval: "Approval needed", audit: "Audit",
  ledger_error: "Ledger error", ledger_warning: "Ledger warning", decisions_error: "Decision trail",
  program: "Program stopped", waiting: "Agent waiting", trace_fault: "Trace problem"};
const SEVERE = new Set(["escalated", "ledger_error", "program"]);
const MODES = {connecting: "Connecting", live: "Live", polling: "Live (polling)", reconnecting: "Reconnecting",
  offline: "Offline", replay: "Replay", export: "Exported replay"};
const FILTERS = [
  ["all", "All", () => true],
  ["message", "Messages", e => e.event === "message"],
  ["gate", "Gates", e => e.event === "gate.result"],
  ["tool", "Tools", e => e.event === "tool.call" || e.event === "artifact.written"],
  ["life", "Lifecycle", e => e.event === "agent.start" || e.event === "agent.stop"],
  ["wait", "Waiting", e => e.event === "human.needed"]];
const EVENT_LOOK = {"message": ["msg", "message"], "gate.result": ["gate", "gate result"],
  "agent.start": ["start", "started"], "agent.stop": ["stop", "stopped"], "tool.call": ["tool", "tool call"],
  "artifact.written": ["file", "wrote"], "human.needed": ["human", "needs a person"]};
const ICONS = {
  play: "FM7 4.5v15l12.5-7.5z",
  pause: "FM6.5 4.5h4v15h-4zM13.5 4.5h4v15h-4z",
  prev: "M18 19 8 12l10-7zM6 5v14",
  next: "M6 5l10 7-10 7zM18 5v14",
  system: "M3 5h18v11H3zM8 20h8M12 16v4",
  light: "M12 8a4 4 0 1 0 0 8a4 4 0 1 0 0-8zM12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4",
  dark: "M20.5 14.2A8.5 8.5 0 1 1 9.8 3.5a6.6 6.6 0 0 0 10.7 10.7z",
  bell: "M6 9a6 6 0 0 1 12 0c0 6.5 2.5 8 2.5 8h-17S6 15.5 6 9M10.2 20.5a2 2 0 0 0 3.6 0",
  x: "M18 6 6 18M6 6l12 12",
  check: "M20 6 9 17l-5-5",
  alert: "M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0zM12 9v4M12 17h.01",
  msg: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z",
  gate: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10zM9 12l2 2 4-4",
  start: "M6 4l13 8-13 8z",
  stop: "M7 7h10v10H7z",
  tool: "M14.7 6.3a4 4 0 0 0-5.4 5.4L3.5 17.5l3 3 5.8-5.8a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.3-.6-.6-2.3z",
  file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6",
  human: "M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2M12 11a4 4 0 1 0 0-8a4 4 0 1 0 0 8z",
  out: "M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"};

const app = {mode: EXPORT ? "export" : "live", conn: "connecting", live: null, liveCount: 0, shown: null,
  bundle: null, stale: true, loading: null, token: 0, frame: -1, timer: null, speed: 1, scope: "auto",
  filter: "all", agent: null, alerts: false, seen: null, opener: null, queued: null, raf: 0, scopes: ""};

function h(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.appendChild(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return node;
}
function sv(tag, attrs, ...kids) {
  const node = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "text") node.textContent = String(value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, String(value));
  }
  for (const kid of kids.flat()) if (kid) node.appendChild(kid);
  return node;
}
function icon(name, cls) {
  const raw = ICONS[name] || ICONS.msg, fill = raw[0] === "F", d = fill ? raw.slice(1) : raw;
  return sv("svg", {viewBox: "0 0 24 24", class: "ico" + (cls ? " " + cls : ""), "aria-hidden": "true", focusable: "false"},
    sv("path", {d, fill: fill ? "currentColor" : "none", stroke: fill ? "none" : "currentColor",
      "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round"}));
}
function clock(ms) {
  if (ms === null || ms === undefined) return "—";
  return new Date(ms).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
}
function stamp(ms) {
  if (ms === null || ms === undefined) return "—";
  return new Date(ms).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit"});
}
function dur(seconds) {
  if (seconds === null || seconds === undefined || !isFinite(seconds)) return "—";
  let s = Math.max(0, Math.round(seconds));
  if (s < 60) return s + "s";
  const m = Math.floor(s / 60);
  s %= 60;
  if (m < 60) return m + "m" + (s ? " " + s + "s" : "");
  const hr = Math.floor(m / 60);
  return hr + "h" + (m % 60 ? " " + (m % 60) + "m" : "");
}
function size(n) {
  if (n < 1024) return n + " B";
  return n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB";
}
const pct = x => Math.round(x * 100) + "%";
const clamp01 = x => Math.max(0, Math.min(1, isFinite(x) ? x : 0));
function describe(value) {
  if (value === null || value === undefined) return "";
  if (typeof value !== "object") return String(value);
  if (Array.isArray(value)) return value.map(describe).join("; ");
  return Object.entries(value).map(([k, v]) => k + ": " + describe(v)).join(", ");
}
function tone(word) {
  const w = String(word || "").toLowerCase();
  if (/^(passed|verified|approved|certified|done|complete|completed|merged|ok|returned|finished|success)$/.test(w)) return "ok";
  if (/^(failed|failure|rejected|blocked|escalate|escalated|error|invalid|exhausted|cancelled|killed|timeout|stalled|audit-blocked|review-rejected|inconsistent)$/.test(w)) return "bad";
  if (/^(waiting|paused|needs-owner|consolidate|merge-gate|pending|stopped|gate-changed|roadmap-changed|approval)$/.test(w)) return "warn";
  return "";
}
const STATUS_TONE = {active: "ok", done: "info", failed: "bad", waiting: "warn", seen: ""};
function badge(text, t) { return h("span", {class: "badge " + (t === undefined ? tone(text) : t), text}); }
function empty(text, cls) { return h("p", {class: "empty" + (cls ? " " + cls : ""), text}); }
function fit(text, px) {
  const chars = Math.max(3, Math.floor(px / 6.6));
  text = String(text || "");
  return text.length > chars ? text.slice(0, chars - 1) + "…" : text;
}
function cellClass(cell) {
  if (cell instanceof Node) return (cell.tagName === "CODE" || cell.tagName === "TIME") && cell.textContent.length <= 24 ? "nw" : null;
  const n = cell === null || cell === undefined ? 0 : String(cell).length;
  return n <= 24 ? "nw" : n > 30 ? "wide" : null;
}
function table(head, rows, note) {
  if (!rows.length) return empty(note || "Nothing recorded yet.");
  const body = h("tbody");
  rows.forEach(row => body.append(h("tr", {class: row.cls || null},
    row.cells.map(cell => h("td", {class: cellClass(cell)}, cell instanceof Node ? cell : (cell === null || cell === undefined ? "" : String(cell)))))));
  return h("div", {class: "tw"}, h("table", null, h("thead", null, h("tr", null, head.map(c => h("th", {scope: "col", text: c})))), body));
}
function meter(ratio, accent) {
  return h("div", {class: "meter", style: accent ? "--accent:" + accent : null}, h("i", {style: "width:" + (clamp01(ratio) * 100).toFixed(1) + "%"}));
}
function fileLink(path) {
  if (typeof path !== "string" || !path) return path || "";
  const rel = path.replace(/^_workspace\//, "");
  if (EXPORT || rel === path) return h("code", {text: path});
  return h("button", {type: "button", class: "linkish", text: path, onclick: e => openFile(rel, e.currentTarget)});
}
function announce(message) {
  const box = $("live");
  box.textContent = "";
  setTimeout(() => { box.textContent = message; }, 30);
}
function safe(id, fn) {
  try { fn(); } catch (err) {
    console.error(id, err);
    const box = id && $(id);
    if (box) box.replaceChildren(empty("This panel could not be drawn: " + err.message, "bad"));
  }
}

function layering(team) {
  const agents = team.agents || [], names = new Set(agents.map(a => a.name));
  const edges = (team.edges || []).filter(e => e.from !== e.to && names.has(e.from) && names.has(e.to));
  const down = new Map(), incoming = new Set(), parented = new Set(), leaders = new Set(), depth = new Map();
  const link = (a, b) => { if (!down.has(a)) down.set(a, []); down.get(a).push(b); };
  agents.forEach(a => { if (a.parent && a.parent !== a.name && names.has(a.parent)) { link(a.parent, a.name); incoming.add(a.name); parented.add(a.name); leaders.add(a.parent); } });
  edges.forEach(e => { link(e.from, e.to); incoming.add(e.to); });
  const spread = root => {
    depth.set(root, 0);
    for (let queue = [root]; queue.length;) {
      while (queue.length) {
        const cur = queue.shift();
        (down.get(cur) || []).forEach(next => { if (!depth.has(next)) { depth.set(next, depth.get(cur) + 1); queue.push(next); } });
      }
      // agents nobody calls sit one column right of whom they report to; their own team follows them
      const reporter = agents.find(a => !depth.has(a.name) && (down.get(a.name) || []).some(n => depth.has(n)));
      if (reporter) {
        depth.set(reporter.name, Math.min(...down.get(reporter.name).filter(n => depth.has(n)).map(n => depth.get(n))) + 1);
        queue.push(reporter.name);
      }
    }
  };
  // One root per separate team (a runner's workers and a hooked CLI session need not meet):
  // the owner, else whoever started others, else whoever nobody calls, else the earliest.
  const linked = a => down.has(a.name) || incoming.has(a.name);
  for (let rest = agents.filter(linked); rest.length; rest = agents.filter(a => linked(a) && !depth.has(a.name))) {
    const free = rest.filter(a => !parented.has(a.name));
    const root = free.find(a => a.name === "owner") || free.find(a => leaders.has(a.name))
      || rest.find(a => !incoming.has(a.name)) || rest[0];
    spread(root.name);
  }
  agents.forEach(a => { if (!depth.has(a.name)) depth.set(a.name, 1); });
  const list = agents.slice().sort((a, b) => depth.get(a.name) - depth.get(b.name) || (a.first || 0) - (b.first || 0) || a.name.localeCompare(b.name));
  return {depth, list, edges};
}

function render(state) {
  app.shown = state;
  safe("lede", () => renderHero(state));
  safe("attention", () => renderAttention(state));
  safe("kpis", () => renderKpis(state));
  safe("frameinfo", () => renderPlayback(state));
  safe("graph", () => renderTeam(state));
  safe("feed", () => renderFeed(state));
  safe("lanes", () => renderLanes(state));
  safe("epics", () => renderEpics(state));
  safe("worklist", () => renderWorklist(state));
  safe("items", () => renderItems(state));
  safe("roles", () => renderRoles(state));
  safe("decisions", () => renderDecisions(state));
  safe("verdicts", () => renderVerdicts(state));
  safe("files", () => renderFiles(state));
  safe(null, () => renderScope(state));
  title();
}
function schedule(state) {
  app.queued = state;
  if (app.raf) return;
  app.raf = requestAnimationFrame(() => { app.raf = 0; const next = app.queued; app.queued = null; if (next) render(next); });
}
function title() {
  const count = app.live ? app.liveCount : (app.shown && app.shown.attention || []).length;
  document.title = (count ? "(" + count + ") " : "") + "Harness viewer";
}
function scopeLabel(scope) {
  if (!scope || scope === "auto") return "following the program";
  return scope === "live" ? "live workspace" : "epic " + scope + " archive";
}

function renderHero(s) {
  const p = s.program, n = s.next, bits = [];
  $("eyebrow").textContent = p ? "Program · evolution loop" : "Evolution loop";
  $("title").textContent = p && p.name ? p.name : "Agent team";
  if (p) {
    const merged = p.epics.filter(e => e.phase === "merged").length;
    bits.push(merged + " of " + p.epics.length + " epics merged");
    bits.push(p.complete ? "program complete" : p.stopped && p.last_stop ? "stopped: " + p.last_stop.action : p.current ? "working on " + p.current : "not started");
  } else if (n) bits.push(n.verified + " of " + n.planned + " items verified");
  else bits.push("no plan recorded yet");
  bits.push("showing " + scopeLabel(s.scope));
  bits.push(app.mode === "live" ? "updated " + clock(s.now) : "as of " + stamp(s.at === null || s.at === undefined ? s.now : s.at));
  $("lede").textContent = bits.join(" · ");
}

function renderAttention(s) {
  const box = $("attention"), list = s.attention || [];
  const severe = list.some(a => SEVERE.has(a.kind));
  box.dataset.tone = !list.length ? "ok" : severe ? "bad" : "warn";
  const body = h("div", {class: "att-body"});
  if (!list.length) body.append(h("strong", {text: "Nothing needs you."}), h("span", {class: "muted", text: " The team can keep going on its own."}));
  else {
    body.append(h("strong", {text: list.length === 1 ? "1 thing needs you" : list.length + " things need you"}));
    const ul = h("ul");
    list.slice(0, 8).forEach(a => ul.append(h("li", null, badge(ATTENTION[a.kind] || a.kind, SEVERE.has(a.kind) ? "bad" : "warn"),
      a.item ? h("code", {text: a.item}) : null, a.detail ? h("span", {text: describe(a.detail)}) : null)));
    if (list.length > 8) ul.append(h("li", {class: "muted", text: "+" + (list.length - 8) + " more"}));
    body.append(ul);
  }
  box.replaceChildren(h("span", {class: "att-ic"}, icon(list.length ? "alert" : "check")), body);
}

function kpi(label, value, sub, ratio, accent) {
  return h("div", {class: "kpi", style: accent ? "--accent:" + accent : null},
    h("div", {class: "label", text: label}), h("div", {class: "value", text: value, title: value}),
    h("div", {class: "sub", text: sub || ""}), ratio === null ? null : meter(ratio));
}
function renderKpis(s) {
  const n = s.next, p = s.program, L = s.ledger || {}, agents = (s.team && s.team.agents) || [], cards = [];
  if (n) cards.push(kpi("Worklist", n.verified + "/" + n.planned,
    n.worklist_complete ? "worklist complete" : n.next ? "next: " + n.next : n.in_progress.length ? n.in_progress.length + " in progress" : "items verified",
    n.planned ? n.verified / n.planned : 0, n.worklist_complete ? "var(--green)" : "var(--blue)"));
  else cards.push(kpi("Worklist", "—", "no plan in this scope", null, "var(--muted)"));
  if (p) {
    const merged = p.epics.filter(e => e.phase === "merged").length, cur = p.epics.find(e => e.id === p.current);
    cards.push(kpi("Epics merged", merged + "/" + p.epics.length,
      p.complete ? "program complete" : cur ? cur.id + " · " + cur.phase : "not started",
      p.epics.length ? merged / p.epics.length : 0, p.complete ? "var(--green)" : "var(--violet)"));
  } else cards.push(kpi("Epics merged", "—", "single milestone, no program", null, "var(--muted)"));
  const session = n && n.session, budget = p ? p.budget_seconds : session ? session.budget_seconds : null;
  const left = p ? p.remaining_seconds : session ? session.remaining_seconds : null;
  if (budget) {
    const ratio = left / budget;
    cards.push(kpi("Budget left", dur(left), "of " + dur(budget) + " · spent " + dur(budget - left), ratio,
      ratio < .15 ? "var(--orange)" : ratio < .35 ? "var(--amber)" : "var(--green)"));
  } else cards.push(kpi("Budget left", "—", "no budget recorded", null, "var(--muted)"));
  let finished = Number(L.finished) || 0, first = Number(L.first_pass) || 0, label = "this scope";
  if (p) {
    const archived = p.epics.filter(e => typeof e.finished === "number");
    if (archived.length) {
      finished = archived.reduce((sum, e) => sum + e.finished, 0);
      first = archived.reduce((sum, e) => sum + (e.first_pass || 0), 0);
      const cur = p.epics.find(e => e.id === p.current);
      if (cur && typeof cur.finished !== "number") { finished += Number(L.finished) || 0; first += Number(L.first_pass) || 0; }
      label = "all epics";
    }
  }
  cards.push(finished ? kpi("First pass", pct(first / finished), first + " of " + finished + " finished items · " + label, first / finished,
    first / finished >= .8 ? "var(--green)" : first / finished >= .5 ? "var(--amber)" : "var(--orange)")
    : kpi("First pass", "—", "no finished items yet", null, "var(--muted)"));
  const count = st => agents.filter(a => a.status === st).length;
  const active = count("active"), waiting = count("waiting"), failed = count("failed");
  cards.push(kpi("Agents active", active + "/" + agents.length,
    agents.length ? [waiting ? waiting + " waiting" : null, failed ? failed + " failed" : null, count("done") + " done"].filter(Boolean).join(" · ") : "no agent activity yet",
    agents.length ? active / agents.length : null, waiting || failed ? "var(--amber)" : "var(--blue)"));
  $("kpis").replaceChildren(...cards);
}

function frames() { return app.bundle ? app.bundle.frames : []; }
function inReplay() { return (app.mode === "replay" || app.mode === "export") && app.bundle && app.frame >= 0; }
function renderPlayback(s) {
  const span = s.span, scrub = $("scrub"), has = !!span;
  ["prev", "play", "next", "scrub", "speed"].forEach(id => { $(id).disabled = !has; });
  $("golive").hidden = EXPORT;
  $("golive").disabled = app.mode === "live";
  playButton();
  if (!has) {
    $("clock").textContent = "Nothing to replay yet";
    $("frameinfo").textContent = "History appears as the team works.";
    $("marks").replaceChildren();
    scrub.setAttribute("aria-valuetext", "No history");
    return;
  }
  const end = Math.max(span.end, span.start + 1), T = inReplay() ? frames()[app.frame] : end;
  scrub.min = span.start;
  scrub.max = end;
  scrub.value = T;
  scrub.style.setProperty("--pct", (clamp01((T - span.start) / (end - span.start)) * 100).toFixed(2) + "%");
  if (inReplay()) {
    const total = frames().length, text = stamp(T) + ", frame " + (app.frame + 1) + " of " + total;
    $("clock").textContent = stamp(T);
    $("frameinfo").textContent = "Frame " + (app.frame + 1) + " of " + total + " · " + dur((T - span.start) / 1000) + " into the run";
    scrub.setAttribute("aria-valuetext", text);
  } else {
    $("clock").textContent = "Live";
    $("frameinfo").textContent = "Drag, press play or use the arrow keys to replay " + dur((span.end - span.start) / 1000) + " of history.";
    scrub.setAttribute("aria-valuetext", "Live, at the latest state");
  }
  const box = $("marks"), width = end - span.start;
  box.replaceChildren(...(s.marks || []).filter(m => m.t >= span.start && m.t <= end).map(m => {
    const kind = m.kind === "epic-start" ? "epic" : m.event === "human.needed" ? "warn" : (tone(m.kind || m.outcome) || "info");
    const what = m.kind === "epic-start" ? "Epic start" : m.event === "human.needed" ? "Needs a person (" + (m.kind || "") + ")" : "Gate " + (m.kind || m.outcome || "");
    const mark = h("span", {class: "mark " + kind, title: what + (m.item ? " · " + m.item : "") + " · " + m.from + " · " + clock(m.t) + (m.summary ? " — " + m.summary : ""),
      style: "left:calc(8px + (100% - 16px) * " + ((m.t - span.start) / width).toFixed(5) + ")"});
    mark.addEventListener("click", () => { pause(); seek(m.t); });
    return mark;
  }));
}
function playButton() {
  const btn = $("play"), playing = !!app.timer;
  btn.replaceChildren(icon(playing ? "pause" : "play"));
  btn.setAttribute("aria-label", playing ? "Pause replay" : "Play replay");
}

function renderTeam(s) {
  const team = s.team || {agents: [], edges: []}, box = $("graph");
  const {depth, list, edges} = layering(team);
  const active = list.filter(a => a.status === "active").length;
  $("team-sub").textContent = list.length ? list.length + " agents · " + edges.length + " links · " + active + " active" : "";
  renderAgentList(list);
  if (!list.length) { box.replaceChildren(empty("No agents yet. Program, runner and hook events draw the team here as it works.")); return; }
  const levels = [...new Set(list.map(a => depth.get(a.name)))].sort((a, b) => a - b);
  const cols = levels.map(level => list.filter(a => depth.get(a.name) === level));
  const W = Math.max(320, box.clientWidth || 800), pad = 14, nh = 48, rowH = 64, nc = cols.length;
  const rows = Math.max(...cols.map(c => c.length));
  const w = Math.round(Math.max(92, Math.min(156, (W - 2 * pad - (nc - 1) * 44) / nc)));
  const gap = nc > 1 ? (W - 2 * pad - w) / (nc - 1) : 0, H = pad * 2 + (rows - 1) * rowH + nh;
  const pos = new Map();
  cols.forEach((col, c) => col.forEach((a, i) => pos.set(a.name, {c, x: nc > 1 ? pad + c * gap : (W - w) / 2,
    y: pad + (rows - col.length) * rowH / 2 + i * rowH})));
  const now = s.at === null || s.at === undefined ? s.now : s.at, sel = app.agent;
  const svg = sv("svg", {viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "img",
    "aria-label": "Team graph with " + list.length + " agents and " + edges.length + " links. The agent list below has the same information."});
  const marker = (id, cls) => sv("marker", {id, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7,
    orient: "auto", markerUnits: "userSpaceOnUse"}, sv("path", {d: "M0 0L10 5L0 10z", class: "arrow " + cls}));
  svg.append(sv("defs", null, marker("arr", ""), marker("arr-hot", "hot"), marker("arr-lit", "lit")));
  const links = sv("g"), nodes = sv("g");
  edges.forEach(e => {
    const a = pos.get(e.from), b = pos.get(e.to);
    let d;
    if (a.c < b.c) {
      const x1 = a.x + w, y1 = a.y + nh / 2 - 5, x2 = b.x - 2, y2 = b.y + nh / 2 - 5, k = (x2 - x1) / 2;
      d = "M" + x1 + " " + y1 + "C" + (x1 + k) + " " + y1 + " " + (x2 - k) + " " + y2 + " " + x2 + " " + y2;
    } else if (a.c > b.c) {
      const x1 = a.x, y1 = a.y + nh / 2 + 5, x2 = b.x + w + 2, y2 = b.y + nh / 2 + 5, k = (x1 - x2) / 2;
      d = "M" + x1 + " " + y1 + "C" + (x1 - k) + " " + y1 + " " + (x2 + k) + " " + y2 + " " + x2 + " " + y2;
    } else {
      const left = a.c === nc - 1 && nc > 1, x = left ? a.x : a.x + w, y1 = a.y + nh / 2, y2 = b.y + nh / 2;
      const bend = (left ? -1 : 1) * (26 + Math.abs(y2 - y1) * .18);
      d = "M" + x + " " + y1 + "C" + (x + bend) + " " + y1 + " " + (x + bend) + " " + y2 + " " + (x + (left ? -2 : 2)) + " " + y2;
    }
    const hot = now - e.last < HOT_MS && e.last <= now, lit = sel && (e.from === sel || e.to === sel);
    const cls = "edge" + (hot ? " hot" : "") + (lit ? " lit" : sel ? " dim" : "");
    links.append(sv("path", {d, class: cls, "stroke-width": Math.min(5, 1.2 + Math.log2(Math.max(1, e.count)) * .8).toFixed(2),
      "marker-end": "url(#" + (lit ? "arr-lit" : hot ? "arr-hot" : "arr") + ")"},
      sv("title", {text: e.from + " → " + e.to + " · " + (e.kind || "message") + " · " + e.count + "× · last " + clock(e.last)})));
  });
  list.forEach(a => {
    const p = pos.get(a.name), picked = sel === a.name;
    const related = !sel || picked || edges.some(e => (e.from === sel && e.to === a.name) || (e.to === sel && e.from === a.name));
    const node = sv("g", {class: "node " + a.status + (picked ? " sel" : "") + (related ? "" : " dim"),
      transform: "translate(" + p.x + "," + p.y + ")", tabindex: 0, role: "button", "aria-pressed": String(picked),
      "aria-label": a.name + ", " + a.status + ", " + a.events + " events" + (a.item ? ", last on " + a.item : "") + ". Press to filter the discussion."});
    node.append(sv("rect", {width: w, height: nh, rx: 11}), glyph(a.status, 17, nh / 2),
      sv("text", {x: 32, y: 20, class: "nm", text: fit(a.name, w - 62)}),
      sv("text", {x: w - 10, y: 20, class: "cnt", text: a.events || ""}),
      sv("text", {x: 32, y: 36, class: "st", text: fit(a.status + (a.item ? " · " + a.item : ""), w - 40)}),
      sv("title", {text: a.name + " · " + a.status + " · " + a.events + " events · first " + clock(a.first) + " · last " + clock(a.last) + (a.parent ? " · started by " + a.parent : "")}));
    node.addEventListener("click", () => pickAgent(a.name));
    node.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pickAgent(a.name); } });
    nodes.append(node);
  });
  svg.append(links, nodes);
  box.replaceChildren(svg);
}
function glyph(status, cx, cy) {
  const g = sv("g", {class: "glyph " + status, transform: "translate(" + cx + "," + cy + ")", "aria-hidden": "true"});
  if (status === "done") g.append(sv("circle", {r: 7.5}), sv("path", {d: "M-3.4 .2l2.3 2.3 4.4-4.6", class: "mk"}));
  else if (status === "failed") g.append(sv("circle", {r: 7.5}), sv("path", {d: "M-2.8-2.8l5.6 5.6M2.8-2.8l-5.6 5.6", class: "mk"}));
  else if (status === "waiting") g.append(sv("circle", {r: 7.5}), sv("path", {d: "M-2-3v6M2-3v6", class: "mk"}));
  else if (status === "active") g.append(sv("circle", {r: 10, class: "ring"}), sv("circle", {r: 5.5}));
  else g.append(sv("circle", {r: 5.5, class: "hollow"}));
  return g;
}
function renderAgentList(list) {
  $("agents").replaceChildren(...list.map(a => h("li", null, h("button", {type: "button", class: "agent-row",
    "aria-pressed": String(app.agent === a.name), onclick: () => pickAgent(a.name)},
    h("strong", {text: a.name}), badge(a.status, STATUS_TONE[a.status]),
    h("span", {class: "muted", text: a.events + " events" + (a.item ? " · last on " + a.item : "") + (a.parent ? " · started by " + a.parent : "") + " · last seen " + clock(a.last)})))));
}
function pickAgent(name) {
  app.agent = app.agent === name ? null : name;
  if (!app.shown) return;
  safe("graph", () => renderTeam(app.shown));
  safe("feed", () => renderFeed(app.shown));
  safe("lanes", () => renderLanes(app.shown));
  announce(app.agent ? "Showing events for " + app.agent : "Showing every agent");
}

function renderFeed(s) {
  const events = s.timeline || [], agent = app.agent;
  const mine = agent ? events.filter(e => e.from === agent || e.to === agent) : events;
  const chips = FILTERS.map(([key, label, test]) => h("button", {type: "button", class: "chip", "aria-pressed": String(app.filter === key),
    onclick: () => { app.filter = key; safe("feed", () => renderFeed(app.shown)); }}, label, h("span", {class: "n", text: mine.filter(test).length})));
  if (agent) chips.push(h("button", {type: "button", class: "chip", "aria-pressed": "true", title: "Show every agent",
    onclick: () => pickAgent(agent)}, "Agent: " + agent, icon("x")));
  $("chips").replaceChildren(...chips);
  const test = (FILTERS.find(f => f[0] === app.filter) || FILTERS[0])[2];
  const matched = mine.filter(test), shown = matched.slice(-FEED_LIMIT).reverse();
  $("feed-sub").textContent = events.length ? "newest first · " + shown.length + " of " + matched.length + (events.length >= TIMELINE ? " (latest " + TIMELINE + ")" : "") : "";
  const box = $("feed");
  if (!shown.length) {
    box.replaceChildren(empty(events.length ? "No events match this filter." : "No messages yet. Program, runner and hook events appear here as the team works."));
    return;
  }
  const groups = [];
  let key = null, list = null;
  shown.forEach(e => {
    const where = e.item || (e.source === "program" ? "Program" : "Not on the worklist");
    const k = where + "|" + (e.round || "");
    if (k !== key) {
      key = k;
      list = h("ul");
      groups.push(h("div", {class: "group"}, h("h3", {text: where + (e.round ? " · round " + e.round : "")}), list));
    }
    list.append(eventRow(e));
  });
  box.replaceChildren(...groups);
}
function eventRow(e) {
  const look = EVENT_LOOK[e.event] || ["msg", e.event];
  const t = e.event === "gate.result" ? (tone(e.kind || e.outcome) || "info") : e.event === "human.needed" ? "warn"
    : e.event === "agent.stop" && FAILED.has(e.kind) ? "bad" : e.event === "agent.start" ? "info" : "";
  const meta = [look[1], e.artifact, e.duration_ms !== null && e.duration_ms !== undefined ? dur(e.duration_ms / 1000) : null,
    e.tokens !== null && e.tokens !== undefined ? describe(e.tokens) + " tokens" : null, e.source ? "from " + e.source : null].filter(Boolean).join(" · ");
  return h("li", {class: "ev"}, h("span", {class: "ev-ic " + t}, icon(look[0])),
    h("div", {class: "ev-body"},
      h("div", {class: "ev-head"}, h("strong", {text: e.from}), e.to ? h("span", {class: "to", text: "→ " + e.to}) : null,
        e.kind ? badge(e.kind, t === "info" ? "" : t) : null,
        h("time", {datetime: new Date(e.t).toISOString(), title: stamp(e.t), text: clock(e.t)})),
      e.summary ? h("div", {class: "ev-sum", text: e.summary}) : null,
      h("div", {class: "ev-meta", text: meta})));
}

const STEPS = [1e3, 2e3, 5e3, 1e4, 15e3, 3e4, 6e4, 12e4, 18e4, 3e5, 6e5, 9e5, 18e5, 36e5, 72e5, 108e5, 216e5, 432e5, 864e5];
function renderLanes(s) {
  const box = $("lanes"), team = s.team || {}, span = s.span;
  const spans = team.spans || [], points = team.points || [];
  if (!span || !(spans.length || points.length)) {
    box.replaceChildren(empty("No agent activity recorded yet. Program and runner journals, or the opt-in trace hooks, fill these lanes."));
    $("lanes-sum").textContent = "";
    $("lanes-sub").textContent = "";
    return;
  }
  const T = s.at === null || s.at === undefined ? null : s.at;
  const t0 = span.start, t1 = Math.max(span.end, span.start + 1000);
  const used = new Set(spans.map(x => x.agent).concat(points.map(x => x.from)));
  const names = layering(team).list.map(a => a.name).filter(n => used.has(n));
  used.forEach(n => { if (!names.includes(n)) names.push(n); });
  const W = Math.max(560, box.clientWidth || 800), labelW = 108, padR = 16, top = 28, laneH = 28;
  const H = top + names.length * laneH + 10, x = t => labelW + (t - t0) / (t1 - t0) * (W - labelW - padR);
  const svg = sv("svg", {width: W, height: H, viewBox: "0 0 " + W + " " + H, role: "img",
    "aria-label": "Activity lanes for " + names.length + " agents from " + stamp(t0) + " to " + stamp(t1) + ". A text summary follows."});
  const maxTicks = Math.max(2, Math.floor((W - labelW) / 96));
  const stepMs = STEPS.find(st => (t1 - t0) / st <= maxTicks) || STEPS[STEPS.length - 1];
  const ticks = sv("g", {class: "tick"});
  for (let t = Math.ceil(t0 / stepMs) * stepMs; t <= t1; t += stepMs) {
    const tx = x(t);
    ticks.append(sv("line", {x1: tx, x2: tx, y1: top - 6, y2: H}),
      sv("text", {x: tx, y: top - 10, "text-anchor": "middle", text: new Date(t).toLocaleTimeString([], stepMs < 6e4 ? {hour: "2-digit", minute: "2-digit", second: "2-digit"} : {hour: "2-digit", minute: "2-digit"})}));
  }
  svg.append(ticks);
  names.forEach((name, i) => {
    const y = top + i * laneH;
    if (i % 2 === 0) svg.append(sv("rect", {x: 0, y, width: W, height: laneH, class: "lane-bg"}));
    const label = sv("text", {x: 10, y: y + 18, class: "lane-label" + (app.agent === name ? " sel" : ""), text: fit(name, labelW - 16)});
    label.addEventListener("click", () => pickAgent(name));
    svg.append(label);
  });
  const row = new Map(names.map((n, i) => [n, top + i * laneH]));
  spans.forEach(sp => {
    const y = row.get(sp.agent);
    if (y === undefined) return;
    const open = sp.end === null || sp.end === undefined, end = open ? (T === null ? t1 : T) : sp.end;
    const x1 = x(sp.start), width = Math.max(3, x(end) - x1);
    svg.append(sv("rect", {x: x1, y: y + 8, width, height: 12, rx: 4, class: "sbar " + (open ? "active open" : sp.status)},
      sv("title", {text: sp.agent + " · " + (sp.kind || "work") + (sp.item ? " · " + sp.item : "") + " · " + clock(sp.start) + "–" + (open ? "now" : clock(sp.end)) + " · " + dur((end - sp.start) / 1000) + (open ? " so far" : "") + " · " + sp.status})));
  });
  points.forEach(p => {
    const y = row.get(p.from);
    if (y === undefined) return;
    const cx = x(p.t), cy = y + 14, human = p.event === "human.needed";
    const t = human ? "warn" : (tone(p.kind || p.outcome) || "info");
    const d = human ? "M" + cx + " " + (cy - 6) + "L" + (cx + 6) + " " + (cy + 5) + "L" + (cx - 6) + " " + (cy + 5) + "Z"
      : "M" + cx + " " + (cy - 6) + "L" + (cx + 6) + " " + cy + "L" + cx + " " + (cy + 6) + "L" + (cx - 6) + " " + cy + "Z";
    svg.append(sv("path", {d, class: "pt " + t}, sv("title", {text: (human ? "Needs a person" : "Gate") + " · " + (p.kind || "") + (p.item ? " · " + p.item : "") + " · " + p.from + " · " + clock(p.t) + (p.summary ? " — " + p.summary : "")})));
  });
  (s.marks || []).filter(m => m.kind === "epic-start" && (T === null || m.t <= T)).forEach(m => {
    const ex = x(m.t);
    svg.append(sv("line", {x1: ex, x2: ex, y1: top - 4, y2: H, class: "epic-line"}),
      sv("text", {x: ex + 3, y: top + 2, class: "epic-tag", text: m.item || "epic"}));
  });
  if (T !== null) {
    const cx = x(T);
    svg.append(sv("line", {x1: cx, x2: cx, y1: top - 8, y2: H, class: "cursor"}));
  }
  box.replaceChildren(svg);
  const counts = new Map();
  (s.timeline || []).forEach(e => counts.set(e.from, (counts.get(e.from) || 0) + 1));
  const busiest = [...counts.entries()].sort((a, b) => b[1] - a[1])[0];
  const gates = points.filter(p => p.event === "gate.result"), humans = points.filter(p => p.event === "human.needed");
  $("lanes-sub").textContent = dur((t1 - t0) / 1000) + " of history";
  $("lanes-sum").textContent = spans.length + " work spans across " + names.length + " agents · " + gates.length + " gate results (" +
    gates.filter(p => tone(p.kind || p.outcome) === "ok").length + " passed) · " + humans.length + " waits for a person" +
    (busiest ? " · busiest: " + busiest[0] + " (" + busiest[1] + " recent events)" : "") + ".";
}

function renderEpics(s) {
  const box = $("epics"), p = s.program, n = s.next;
  if (!p) {
    const session = n && n.session;
    if (!session) { box.replaceChildren(empty("No program or session recorded. Epics appear here once program.py freezes a roadmap.")); return; }
    box.replaceChildren(h("div", {class: "label", text: "Session"}),
      h("div", {class: "facts"}, h("span", null, "lead ", h("b", {text: session.owner || "none"})),
        h("span", null, "active ", h("b", {text: dur(session.active_seconds)})),
        h("span", null, "left ", h("b", {text: dur(session.remaining_seconds)}))),
      meter(session.budget_seconds ? session.active_seconds / session.budget_seconds : 0),
      session.handoff ? h("p", {class: "muted small", text: "Handoff: " + session.handoff}) : null);
    return;
  }
  const spent = p.budget_seconds ? p.spent_seconds / p.budget_seconds : 0, ratio = 1 - spent;
  const status = p.complete ? badge("complete", "ok") : p.stopped && p.last_stop ? badge("stopped · " + p.last_stop.action, tone(p.last_stop.action) || "warn") : badge("running", "info");
  const parts = [h("div", {class: "summary"}, h("div", {class: "big", text: dur(p.remaining_seconds)}),
      h("div", null, h("div", {text: "left of " + dur(p.budget_seconds)}), h("div", {class: "muted small", text: dur(p.spent_seconds) + " spent"}))),
    meter(spent, ratio < .15 ? "var(--orange)" : ratio < .35 ? "var(--amber)" : "var(--blue)"),
    h("div", {class: "facts"}, status, p.last_stop && p.last_stop.reason ? h("span", {text: p.last_stop.reason}) : null)];
  p.epics.forEach(e => {
    const at = PHASES.indexOf(e.phase), current = e.id === p.current && !p.complete;
    const steps = h("ol", {class: "steps", "aria-label": "Phase of " + e.id + ": " + e.phase},
      PHASES.map((ph, i) => h("li", {class: i < at || (i === at && ph === "merged") ? "done" + (i === at ? " cur" : "") : i === at ? "cur" : null,
        "aria-current": i === at ? "step" : null, title: ph, text: ph})));
    const facts = h("div", {class: "facts"},
      h("span", null, "round ", h("b", {text: e.round})), h("span", null, h("b", {text: e.reviews}), " reviews"),
      typeof e.first_pass_rate === "number" ? h("span", null, "first pass ", h("b", {text: pct(e.first_pass_rate)})) : null,
      e.worker_seconds ? h("span", null, "workers ", h("b", {text: dur(e.worker_seconds)})) : null,
      e.needs && e.needs.length ? h("span", null, "needs ", h("b", {text: e.needs.join(", ")})) : null,
      e.branch ? h("code", {text: e.branch}) : null,
      typeof e.url === "string" && /^https:\/\//.test(e.url) ? h("a", {href: e.url, target: "_blank", rel: "noopener noreferrer"}, "pull request ", icon("out")) : null);
    parts.push(h("div", {class: "epic-card" + (current ? " current" : "")},
      h("div", {class: "epic-h"}, h("span", {class: "epic-id", text: e.id}), h("strong", {text: e.title || ""}),
        badge(e.mode, e.mode === "auto" ? "vio" : ""), badge(e.phase, e.phase === "merged" ? "ok" : e.phase === "pending" ? "" : "info")),
      steps, facts));
  });
  box.replaceChildren(...parts);
}

function renderWorklist(s) {
  const box = $("worklist"), n = s.next, L = s.ledger || {}, plan = L.plan;
  if (!n || !plan) { box.replaceChildren(empty("No plan recorded in this scope.")); return; }
  const dropped = Object.keys(n.dropped || {}).length;
  const completion = n.certification === "not_checked"
    ? (n.worklist_complete ? "Worklist complete. Certification comes from the independent audit, not the viewer." : "In progress.")
    : n.milestone_complete ? "Milestone complete." : "Milestone open.";
  const parts = [h("div", {class: "summary"}, h("div", {class: "big", text: n.verified + "/" + n.planned}),
      h("div", null, h("div", {text: "items verified" + (dropped ? " · " + dropped + " dropped" : "")}), h("div", {class: "muted small", text: completion}))),
    meter(n.planned ? n.verified / n.planned : 0, n.worklist_complete ? "var(--green)" : "var(--blue)")];
  const facts = [];
  if (n.next) facts.push(h("span", null, "next ", h("code", {text: n.next})));
  if (n.in_progress && n.in_progress.length) facts.push(h("span", null, "in progress ", h("b", {text: n.in_progress.map(x => x.item + " (" + x.action + ")").join(", ")})));
  if (n.session) facts.push(h("span", null, "lead ", h("b", {text: n.session.owner || "none"})), h("span", null, "left at last refresh ", h("b", {text: dur(n.session.remaining_seconds)})));
  if (facts.length) parts.push(h("div", {class: "facts"}, facts));
  parts.push(table(["Item", "Status", "Decision or blocked by"], plan.items.map(key => {
    const item = L.items[key], unmet = n.blocked[key], gone = plan.dropped[key];
    const status = gone ? "dropped" : item ? item.action : unmet ? "blocked" : "runnable";
    return {cls: status === "done" ? "ok" : status === "escalate" || status === "paused" ? "bad" : null,
      cells: [h("code", {text: key}), badge(status, status === "runnable" ? "info" : undefined), describe(gone) || (unmet ? "needs " + unmet.join(", ") : item && item.reason ? item.reason : "")]};
  })));
  if (plan.gates.length) parts.push(h("h3", {class: "sub-h", text: "Gates"}), table(["Gate", "Approval"], plan.gates.map(g => ({
    cls: plan.approved[g] ? "ok" : "warn", cells: [h("code", {text: g}), plan.approved[g] ? badge("approved: " + describe(plan.approved[g]), "ok") : badge("pending", "warn")]}))));
  box.replaceChildren(...parts);
}
function renderItems(s) {
  const L = s.ledger || {}, lim = s.limits || {max_failures: 8, routes: []};
  $("items").replaceChildren(table(["Item", "Action", "Failures", "Attempts per class", "Evidence"],
    Object.entries(L.items || {}).map(([key, v]) => ({
      cls: v.action === "escalate" || v.action === "paused" ? "bad" : v.action === "done" ? "ok" : v.failures ? "warn" : null,
      cells: [h("code", {text: key}), h("span", null, badge(v.action), v.reason ? " " + v.reason : ""),
        v.failures + "/" + lim.max_failures,
        Object.entries(v.attempts || {}).map(([c, a]) => c + " " + a + "/" + lim.routes.length).join(", ") || "—",
        fileLink(v.evidence)]})), "No items started in this scope."));
}
function renderRoles(s) {
  const roles = s.roles || {}, lim = s.limits || {}, parts = [];
  parts.push(table(["Role", "Owned", "Finished", "First pass", "Failures", "Classes", "Caught by"],
    Object.entries(roles).map(([role, v]) => ({cells: [h("strong", {text: role}), describe(v.owned), v.finished,
      v.finished ? v.first_pass + " (" + pct(v.first_pass / v.finished) + ")" : v.first_pass, v.failures, describe(v.classes) || "—", describe(v.caught_by) || "—"]})),
    "No role scorecard in this ledger."));
  if (s.unattributed) parts.push(h("p", {class: "small"}, badge("unattributed", "warn"), " " + s.unattributed + " failures have no owning role."));
  Object.entries(s.briefs || {}).forEach(([role, b]) => {
    parts.push(h("h3", {class: "sub-h", text: "Briefs · " + role}));
    const active = b.active || [], dropped = b.dropped || [];
    parts.push(active.length ? h("ol", {class: "small"}, active.map(x => h("li", {text: describe(x)}))) : empty("No active briefs."));
    if (dropped.length) parts.push(h("p", {class: "muted small", text: "Dropped (older than the newest " + (lim.brief_limit || "") + "): " + describe(dropped)}));
  });
  $("roles").replaceChildren(...parts);
}
function renderDecisions(s) {
  const parts = [];
  if (s.decisions_error) parts.push(empty(s.decisions_error, "bad"));
  const iso = ts => { const ms = Date.parse(ts); return isFinite(ms) ? h("time", {datetime: ts, title: stamp(ms), text: clock(ms)}) : ts; };
  parts.push(table(["#", "When", "Item", "Decision", "Why", "Result"], (s.decisions || []).slice().reverse().map(d => ({
    cls: d.superseded ? "sup" : null,
    cells: [d.id, iso(d.ts), d.item, h("span", null, h("strong", {text: d.decision}), d.phase ? h("div", {class: "muted small", text: d.phase}) : null,
      d.supersedes ? h("div", {class: "muted small", text: "replaces #" + d.supersedes}) : null), d.why,
      h("span", null, d.result || "", d.result && d.evidence ? " " : "", d.evidence ? fileLink(d.evidence) : null)]})),
    "No decisions recorded yet."));
  $("decisions").replaceChildren(...parts);
}
function renderVerdicts(s) {
  const parts = [table(["Run", "Decision", "Reason", "Counts", "Slot wins", "Judge", "Calls", "Cost"],
    (s.verdicts || []).map(v => ({cells: [h("code", {text: v.run}), badge(v.decision), v.reason, describe(v.counts), describe(v.slot_wins),
      describe(v.judge_slot_wins), v.calls, v.cost_usd === null || v.cost_usd === undefined ? "—" : "$" + Number(v.cost_usd).toFixed(2)]})),
    "No M1 evaluation runs in this workspace.")];
  (s.unreadable_verdicts || []).forEach(u => parts.push(h("p", {class: "small"}, badge("unreadable", "bad"), " " + u.run + ": " + u.error)));
  (s.incomplete_runs || []).forEach(r => parts.push(h("p", {class: "small"}, badge("incomplete", "warn"), " " + r + " has no benchmark.json")));
  $("verdicts").replaceChildren(...parts);
}
function renderFiles(s) {
  if (EXPORT) return;
  const query = $("file-filter").value.trim().toLowerCase(), files = s.files || [];
  const shown = query ? files.filter(f => f.path.toLowerCase().includes(query)) : files;
  $("files-sub").textContent = files.length + " files" + (s.files_capped ? " (listing capped)" : "");
  $("files").replaceChildren(table(["File", "Size", "Modified"], shown.map(f => ({
    cells: [h("button", {type: "button", class: "linkish", text: f.path, onclick: e => openFile(f.path, e.currentTarget)}), size(f.size), stamp(f.mtime * 1000)]})),
    query ? "No files match." : "No files in _workspace/ yet."));
}
function renderScope(s) {
  const select = $("scope"), scopes = s.scopes || ["live"], sig = scopes.join(",");
  if (app.scopes !== sig) {
    app.scopes = sig;
    select.replaceChildren(h("option", {value: "auto", text: "Follow the program"}),
      ...scopes.map(sc => h("option", {value: sc, text: sc === "live" ? "Live workspace" : "Epic " + sc + " (archived)"})));
  }
  select.value = app.scope;
  select.disabled = app.mode !== "live";
}

function frameState(b, i) {
  const state = {}, T = b.frames[i];
  b.keys.forEach((key, j) => { state[key] = b.sections[b.index[i][j]]; });
  Object.assign(state, b.static);
  let lo = 0, hi = b.events.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (b.events[mid].t <= T) lo = mid + 1; else hi = mid; }
  state.timeline = b.events.slice(Math.max(0, lo - TIMELINE), lo);
  const team = state.team || {agents: [], edges: []};
  state.team = {agents: team.agents, edges: team.edges,
    spans: b.spans.filter(sp => sp.start <= T).map(sp => sp.end !== null && sp.end !== undefined && sp.end <= T ? sp : Object.assign({}, sp, {end: null, status: "active"})),
    points: b.points.filter(p => p.t <= T)};
  state.at = T;
  state.now = T;
  return state;
}
function frameAt(list, t) {
  let lo = 0, hi = list.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (list[mid] <= t) lo = mid + 1; else hi = mid; }
  return Math.max(0, lo - 1);
}
function setBusy(on) { $("playback").classList.toggle("busy", on); }
async function loadBundle() {
  if (EXPORT || (app.bundle && !app.stale)) return app.bundle;
  if (!app.loading) {
    setBusy(true);
    app.loading = fetch("/api/replay").then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(b => { app.bundle = b; app.stale = false; return b; })
      .finally(() => { app.loading = null; setBusy(false); });
  }
  return app.loading;
}
async function replayTo(pick) {
  const token = ++app.token;
  let b = app.bundle;
  if (app.mode === "live") {
    try { b = await loadBundle(); } catch (err) { announce("Replay is unavailable: " + err.message); return false; }
    if (token !== app.token) return false;
  }
  if (!b || !b.frames.length) { announce("Nothing to replay yet."); return false; }
  if (!EXPORT && app.mode !== "replay") { app.mode = "replay"; modePill(); }
  showFrame(Math.max(0, Math.min(b.frames.length - 1, pick(b.frames))));
  return true;
}
function showFrame(i) {
  app.frame = i;
  schedule(frameState(app.bundle, i));
}
function seek(t) { return replayTo(list => frameAt(list, t)); }
function step(delta) { return replayTo(list => app.mode === "live" || app.frame < 0 ? list.length - 1 + Math.min(0, delta) : app.frame + delta); }
async function play() {
  const ok = await replayTo(list => app.mode === "live" || app.frame < 0 || app.frame >= list.length - 1 ? 0 : app.frame);
  if (!ok) return;
  clearInterval(app.timer);
  app.timer = setInterval(() => {
    if (!app.bundle || app.frame >= app.bundle.frames.length - 1) { pause(); announce("Replay reached the end."); return; }
    showFrame(app.frame + 1);
  }, FRAME_MS / app.speed);
  playButton();
}
function pause() {
  if (app.timer) { clearInterval(app.timer); app.timer = null; }
  playButton();
}
function goLive() {
  if (EXPORT) return;
  app.token++;
  pause();
  app.mode = "live";
  app.frame = -1;
  modePill();
  if (app.live) render(app.live); else poll();
  announce("Back to the live view.");
}
function modePill() {
  const pill = $("mode"), mode = app.mode === "live" ? app.conn : app.mode;
  pill.dataset.mode = mode;
  pill.lastChild.textContent = MODES[mode] || mode;
}

async function getState(scope) {
  const query = scope && scope !== "auto" ? "?scope=" + encodeURIComponent(scope) : "";
  const response = await fetch("/api/state" + query);
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}
async function onLive(state) {
  app.stale = true;
  alertsFor(state);
  if (app.scope !== "auto") {
    try { state = await getState(app.scope); } catch (err) { app.scope = "auto"; }
  }
  app.live = state;
  if (app.mode === "live") schedule(state); else title();
}
async function poll() {
  try {
    const state = await getState("auto");
    if (app.conn !== "live") app.conn = "polling";
    modePill();
    await onLive(state);
  } catch (err) { app.conn = "offline"; modePill(); }
}
function connect() {
  if (window.EventSource) {
    const source = new EventSource("/events");
    source.addEventListener("state", e => { app.conn = "live"; modePill(); onLive(JSON.parse(e.data)); });
    source.onopen = () => { app.conn = "live"; modePill(); };
    source.onerror = () => { app.conn = "reconnecting"; modePill(); };
    setInterval(() => { if (source.readyState !== 1) poll(); }, 5000);
  } else { poll(); setInterval(poll, 3000); }
}

const alertKey = a => a.kind + "|" + (a.item || "") + "|" + describe(a.detail);
function alertsFor(state) {
  const list = state.attention || [], keys = list.map(alertKey);
  app.liveCount = list.length;
  if (app.seen === null) { app.seen = new Set(keys); title(); return; }
  const fresh = list.filter(a => !app.seen.has(alertKey(a)));
  app.seen = new Set(keys);
  title();
  if (!fresh.length) return;
  announce(fresh.length === 1 ? "Needs you: " + (ATTENTION[fresh[0].kind] || fresh[0].kind) : fresh.length + " new things need you");
  if (!app.alerts || !("Notification" in window) || Notification.permission !== "granted") return;
  fresh.slice(0, 3).forEach(a => {
    try { new Notification("Harness: " + (ATTENTION[a.kind] || a.kind), {body: [a.item, describe(a.detail)].filter(Boolean).join(" — "), tag: alertKey(a)}); }
    catch (err) { /* some browsers only allow notifications from a service worker */ }
  });
}
async function toggleAlerts() {
  app.alerts = !app.alerts;
  if (app.alerts && "Notification" in window && Notification.permission === "default") {
    try { await Notification.requestPermission(); } catch (err) { /* permission prompt unavailable */ }
  }
  try { localStorage.setItem("hk-alerts", app.alerts ? "1" : "0"); } catch (err) { /* storage blocked */ }
  alertsButton();
}
function alertsButton() {
  const btn = $("alerts"), granted = "Notification" in window && Notification.permission === "granted";
  const text = !app.alerts ? "Alerts off" : granted ? "Alerts on" : "Alerts: page only";
  btn.setAttribute("aria-pressed", String(app.alerts));
  btn.setAttribute("aria-label", text);
  btn.title = !app.alerts ? "Tell me when something needs me" : granted ? "Desktop notifications are on" : "Notifications are blocked here; the tab title and banner still update";
  btn.replaceChildren(icon("bell"), h("span", {class: "lbl", text}));
}
function setTheme(choice) {
  const root = document.documentElement;
  if (choice === "light" || choice === "dark") root.setAttribute("data-theme", choice); else root.removeAttribute("data-theme");
  document.querySelectorAll("[data-set-theme]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.setTheme === (choice || "system"))));
  try { localStorage.setItem("hk-theme", choice || "system"); } catch (err) { /* storage blocked */ }
}

async function openFile(path, opener) {
  if (EXPORT) return;
  app.opener = opener || document.activeElement;
  $("drawer-title").textContent = path;
  $("drawer-body").textContent = "Loading…";
  $("drawer").hidden = false;
  document.body.classList.add("locked");
  $("drawer-close").focus();
  try {
    const response = await fetch("/api/file?path=" + encodeURIComponent(path));
    $("drawer-body").textContent = response.ok ? (await response.json()).content : "This file cannot be shown: it is missing, binary or outside _workspace/.";
  } catch (err) { $("drawer-body").textContent = "This file cannot be shown right now."; }
}
function closeDrawer() {
  if ($("drawer").hidden) return;
  $("drawer").hidden = true;
  document.body.classList.remove("locked");
  if (app.opener && document.contains(app.opener)) app.opener.focus();
}
async function decode(text) {
  if (!window.DecompressionStream) throw new Error("this browser cannot unpack the export (it needs DecompressionStream)");
  const bytes = Uint8Array.from(atob(text), c => c.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return JSON.parse(await new Response(stream).text());
}

function wire() {
  document.querySelectorAll("[data-set-theme]").forEach(b => {
    b.append(icon(b.dataset.setTheme));
    b.addEventListener("click", () => setTheme(b.dataset.setTheme));
  });
  let stored = "system";
  try { stored = localStorage.getItem("hk-theme") || "system"; app.alerts = localStorage.getItem("hk-alerts") === "1"; } catch (err) { /* storage blocked */ }
  setTheme(stored);
  alertsButton();
  $("alerts").addEventListener("click", toggleAlerts);
  $("prev").append(icon("prev"));
  $("next").append(icon("next"));
  $("drawer-close").append(icon("x"));
  playButton();
  $("prev").addEventListener("click", () => { pause(); step(-1); });
  $("next").addEventListener("click", () => { pause(); step(1); });
  $("play").addEventListener("click", () => { if (app.timer) pause(); else play(); });
  $("golive").addEventListener("click", goLive);
  $("speed").addEventListener("change", e => { app.speed = Number(e.target.value) || 1; if (app.timer) play(); });
  const scrub = $("scrub");
  scrub.addEventListener("input", () => { pause(); seek(Number(scrub.value)); });
  scrub.addEventListener("keydown", e => {
    const moves = {ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -10, PageUp: 10};
    if (e.key in moves) { e.preventDefault(); pause(); step(moves[e.key]); }
    else if (e.key === "Home") { e.preventDefault(); pause(); replayTo(() => 0); }
    else if (e.key === "End") { e.preventDefault(); pause(); replayTo(list => list.length - 1); }
  });
  $("scope").addEventListener("change", async e => {
    app.scope = e.target.value;
    try { app.live = await getState(app.scope); render(app.live); announce("Showing " + scopeLabel(app.scope)); }
    catch (err) { announce("Cannot show that scope: " + err.message); app.scope = "auto"; }
  });
  $("file-filter").addEventListener("input", () => { if (app.shown) safe("files", () => renderFiles(app.shown)); });
  $("drawer-close").addEventListener("click", closeDrawer);
  $("drawer").addEventListener("click", e => { if (e.target === $("drawer")) closeDrawer(); });
  document.addEventListener("keydown", e => {
    if ($("drawer").hidden) return;
    if (e.key === "Escape") { e.preventDefault(); closeDrawer(); }
    else if (e.key === "Tab") {
      const first = $("drawer-close"), last = $("drawer-body");
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  });
  const narrow = window.matchMedia("(max-width: 560px)");
  const sync = () => { $("team-list").open = narrow.matches; };
  if (narrow.addEventListener) narrow.addEventListener("change", sync);
  sync();
  if (window.ResizeObserver) {
    let last = "";
    new ResizeObserver(() => {
      const width = $("graph").clientWidth + "x" + $("lanes").clientWidth;
      if (width !== last) { last = width; if (app.shown) schedule(app.shown); }
    }).observe($("main"));
  }
}

async function start() {
  wire();
  modePill();
  if (!EXPORT) { connect(); return; }
  ["golive", "scope-box", "alerts", "files-card"].forEach(id => { $(id).hidden = true; });
  try { app.bundle = await decode(PACKED); }
  catch (err) {
    $("lede").textContent = "This export could not be opened: " + err.message + ".";
    return;
  }
  $("foot").replaceChildren(h("span", {text: "Exported replay"}), h("span", {text: "generated " + stamp(app.bundle.generated)}), h("span", {text: "secrets redacted"}));
  if (!app.bundle.frames.length) { $("lede").textContent = "This export has no recorded activity to replay."; return; }
  showFrame(app.bundle.frames.length - 1);
}
start();
</script>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", choices=("serve", "export"), default="serve")
    parser.add_argument("--port", type=int, default=8765, help="serve: port on 127.0.0.1 (0 picks a free one)")
    parser.add_argument("--out", type=Path, help="export: the HTML file to write")
    parser.add_argument("--force", action="store_true", help="export: replace an existing file")
    args = parser.parse_args(argv)
    if args.command == "export":
        if not args.out:
            parser.error("export needs --out FILE")
        try:
            out = export(Path.cwd(), args.out, args.force)
        except (ValueError, OSError) as error:
            print(f"cannot export: {error}", file=sys.stderr)
            return 1
        print(out, flush=True)
        return 0
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    try:
        server = make_server(Path.cwd(), args.port)
    except OSError as error:
        print(f"cannot listen on {HOST}:{args.port}: {error}", file=sys.stderr)
        return 1
    print(f"http://{HOST}:{server.server_address[1]}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stopping.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
