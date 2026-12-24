#!/usr/bin/env python3
"""Agent-team trace events (schema v1).

Opt-in capture from Claude Code and Copilot CLI hooks into per-writer shards under
_workspace/traces/, adapters that read the program, runner and ledger journals as the same
events, and a tolerant merged reader for the viewer. Python 3.10+, standard library only.

    python3 scripts/traces.py hooks            print the opt-in hook config; writes nothing
    python3 scripts/traces.py hooks --write    merge it into .claude/settings.local.json
    python3 scripts/traces.py hook             run by a CLI hook: the hook JSON is on stdin
    python3 scripts/traces.py emit --event message --from lead --to qa --summary TEXT
    python3 scripts/traces.py list [--json]    merged, redacted events (read-only)

Writers never raise into the caller, and `hook` prints nothing and always exits 0: tracing
must never break, block or steer an agent run.
"""

import argparse
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # hooks run in the user's project: leave no __pycache__ there
sys.path.insert(0, str(Path(__file__).resolve().parent))

from redaction import redact, redact_value  # noqa: E402

try:
    import fcntl
except ImportError:  # Windows: appends stay single writes, without the lock
    fcntl = None

SCHEMA = 1
WORKSPACE = "_workspace"
TRACES = "traces"
EVENTS = ("agent.start", "agent.stop", "message", "tool.call", "gate.result", "artifact.written",
          "human.needed")
SUMMARY_LIMIT = 300
LINE_LIMIT = 8 * 1024
READ_LIMIT = 16 * 1024 * 1024
SHARD_LIMIT = 2000
STDIN_LIMIT = 4 * 1024 * 1024
UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "SubagentStart",
               "SubagentStop", "Stop", "Notification", "SessionEnd")
# `|| true`: a missing script must not exit 2, which Claude Code treats as "block this tool".
HOOK_COMMAND = 'python3 "${CLAUDE_PROJECT_DIR:-.}/scripts/traces.py" hook || true'
SETTINGS = Path(".claude/settings.local.json")
AGENT_TOOLS = {"Agent", "Task", "task"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "create", "edit", "write",
               "str_replace_editor"}
FAILED_STOPS = {"stalled", "timeout", "exhausted", "error", "cancelled", "failed", "killed"}
OWNER_STOPS = {"needs-owner", "waiting", "consolidate", "exhausted", "review-rejected",
               "audit-blocked", "gate-changed", "roadmap-changed", "inconsistent", "paused",
               "stopped", "cancelled", "invalid"}


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def parse_ts(value) -> int | None:
    """Epoch milliseconds from an int/float (already ms) or an ISO-8601 string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if math.isfinite(value) and 0 <= value < 1e15 else None
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return max(0, int(moment.timestamp() * 1000))
        except (ValueError, OverflowError, OSError):
            return None
    return None


def clip(value, limit: int = SUMMARY_LIMIT) -> str | None:
    """One redacted line of at most `limit` characters (redacted before cutting)."""
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = redact(" ".join(text.split()))
    if not text:
        return None
    return text if len(text) <= limit else text[:limit - 1] + "…"


def safe(value, fallback: str) -> str:
    text = UNSAFE.sub("-", str(value or "")).strip("-.")[:48]
    return text or fallback


def label(value, fallback: str) -> str:
    """An agent name: short, lowercase, one line."""
    text = " ".join(str(value or "").split()).lower()[:40]
    return text or fallback


def record(event: str, actor: str, ts: int | None = None, **fields) -> dict:
    """A record to write now: `ts` defaults to the current time."""
    out = {"v": SCHEMA, "ts": ts if ts is not None else now_ms(), "event": event, "from": actor}
    out.update({key: value for key, value in fields.items() if value not in (None, "")})
    return out


def adapted(rec: dict, event: str, actor, source: str, run_id: str, **fields) -> dict:
    """A journal record read as a trace event; an untimed record stays untimed (see settle)."""
    out = {"v": SCHEMA, "ts": parse_ts(rec.get("at_ms")), "event": event,
           "from": actor or "unknown", "run_id": run_id, "source": source}
    out.update({key: value for key, value in fields.items() if value not in (None, "")})
    out.update(src=rec["src"], n=rec["n"], ref=rec.get("id"))
    return normalize(out)


# ----- writer -----

def shard_path(root: Path, run_id: str, agent: str, writer: str) -> Path:
    return (Path(root) / WORKSPACE / TRACES / safe(run_id, "run")
            / f"{safe(agent, 'agent')}-{safe(writer, 'w')}.jsonl")


def append(root: Path, run_id: str, agent: str, writer: str, rec: dict) -> Path | None:
    """Append one record to its writer's shard as a single locked write.

    Writes nothing when the project has no _workspace/ (it is never created here) and
    returns None instead of raising on any failure."""
    try:
        if not (Path(root) / WORKSPACE).is_dir():
            return None
        data = (json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        if len(data) > LINE_LIMIT:
            rec = dict(rec, summary=clip(rec.get("summary"), 120))
            data = (json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            if len(data) > LINE_LIMIT:
                return None
        path = shard_path(root, run_id, agent, writer)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                     0o600)
        try:
            if fcntl:
                fcntl.flock(fd, fcntl.LOCK_EX)
            while data:
                data = data[os.write(fd, data):]
        finally:
            os.close(fd)  # also releases the lock
        return path
    except Exception:  # noqa: BLE001 - tracing must never break the caller
        return None


# ----- hook capture -----

def source_of(payload: dict, env) -> str:
    if "permission_mode" in payload or "prompt_id" in payload:
        return "claude"
    if "timestamp" in payload:
        return "copilot"
    if env.get("CLAUDECODE"):
        return "claude"
    if env.get("COPILOT_CLI"):
        return "copilot"
    return "hook"


def tool_input(payload: dict) -> dict:
    value = payload.get("tool_input")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def relative(path, root: Path) -> str | None:
    if not isinstance(path, str) or not path:
        return None
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError, RuntimeError):
        return Path(path).name or None


def describe_tool(name: str, args: dict, root: Path) -> str | None:
    for key in ("description", "command", "file_path", "path", "pattern", "url", "query"):
        value = args.get(key)
        if isinstance(value, str) and value:
            if key in ("file_path", "path"):
                value = relative(value, root)
            return clip(value, 160)
    return None


def from_hook(payload: dict, env, root: Path) -> dict | None:
    """Map one Claude Code or Copilot CLI hook payload to a trace record, or None to skip."""
    hook = payload.get("hook_event_name") or payload.get("hookEventName")
    lead = label(env.get("HARNESS_ROLE"), "lead")
    parent = label(env.get("HARNESS_PARENT"), "owner")
    sub = payload.get("agent_type")
    actor = label(sub, lead) if isinstance(sub, str) and sub else lead
    args = tool_input(payload)
    tool = payload.get("tool_name") or ""
    ts = parse_ts(payload.get("timestamp"))
    common = {"ts": ts, "agent_id": clip(payload.get("agent_id"), 64)}
    if hook == "SessionStart":
        return record("agent.start", lead, to=parent, kind=clip(payload.get("source"), 40), **common)
    if hook == "SessionEnd":
        return record("agent.stop", lead, to=parent, kind=clip(payload.get("reason"), 40), **common)
    if hook == "UserPromptSubmit":
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or prompt.lstrip().startswith("<task-notification>"):
            return None  # a background-agent notification; SubagentStop already recorded it
        return record("message", parent, to=lead, kind="prompt", summary=clip(prompt), **common)
    if hook == "PreToolUse":
        if tool not in AGENT_TOOLS:
            return None
        target = args.get("subagent_type") or args.get("agent_type") or args.get("name")
        return record("message", actor, to=label(target, "subagent"), kind="delegate",
                      summary=clip(args.get("description") or args.get("prompt")), **common)
    if hook == "PostToolUse":
        duration = payload.get("duration_ms")
        duration = duration if isinstance(duration, int) and not isinstance(duration, bool) else None
        if tool in AGENT_TOOLS:
            return None  # covered by SubagentStart / SubagentStop
        if tool == "SendMessage":
            target = args.get("recipient") or args.get("to") or "team"
            return record("message", actor, to=label(target, "team"), kind=clip(args.get("type"), 40)
                          or "message", summary=clip(args.get("summary") or args.get("content")
                                                    or args.get("message")), **common)
        if tool in ("TaskCreate", "TaskUpdate"):
            return record("message", actor, to=label(args.get("owner"), "team"), kind="task",
                          summary=clip(args.get("subject") or args.get("description")
                                       or args.get("status")), **common)
        if tool in WRITE_TOOLS:
            path = args.get("file_path") or args.get("path") or args.get("notebook_path")
            return record("artifact.written", actor, kind=tool, artifact=relative(path, root),
                          duration_ms=duration, **common)
        result = payload.get("tool_result")
        outcome = result.get("result_type") if isinstance(result, dict) else None
        return record("tool.call", actor, kind=clip(tool, 60) or "tool",
                      summary=describe_tool(tool, args, root), duration_ms=duration,
                      outcome=clip(outcome, 40), **common)
    if hook == "SubagentStart":
        return record("agent.start", actor, to=lead, kind="subagent", **common)
    if hook == "SubagentStop":
        return record("agent.stop", actor, to=lead, kind=clip(payload.get("stop_reason"), 40),
                      summary=clip(payload.get("last_assistant_message")), **common)
    if hook == "Stop":
        message = payload.get("last_assistant_message")
        if not isinstance(message, str) or not message.strip():
            return None
        return record("message", lead, to=parent, kind="reply", summary=clip(message), **common)
    if hook == "Notification":
        return record("human.needed", lead, to=parent,
                      kind=clip(payload.get("notification_type"), 40) or "notification",
                      summary=clip(payload.get("message")), **common)
    if isinstance(hook, str) and hook:
        return record("message", actor, kind=clip(hook, 40), **common)
    return None


def project_root(payload: dict, env) -> Path | None:
    for candidate in (env.get("CLAUDE_PROJECT_DIR"), payload.get("cwd"), os.getcwd()):
        if isinstance(candidate, str) and candidate and (Path(candidate) / WORKSPACE).is_dir():
            return Path(candidate)
    return None


def hook(stream, env) -> int:
    try:
        payload = json.loads(stream.read(STDIN_LIMIT) or "null")
        if not isinstance(payload, dict):
            return 0
        root = project_root(payload, env)
        if root is None:
            return 0
        rec = from_hook(payload, env, root)
        if rec is None:
            return 0
        session = payload.get("session_id")
        rec["source"] = source_of(payload, env)
        rec["run_id"] = clip(env.get("HARNESS_RUN_ID") or session, 64) or "session"
        for key, name in (("item", "HARNESS_ITEM"), ("dispatch", "HARNESS_DISPATCH")):
            if env.get(name):
                rec[key] = clip(env[name], 64)
        writer = str(session)[:12] if isinstance(session, str) and session else str(os.getppid())
        append(root, rec["run_id"], label(env.get("HARNESS_ROLE"), "lead"), writer, rec)
    except Exception:  # noqa: BLE001 - a hook must never fail the agent
        pass
    return 0


def hooks_config() -> dict:
    entry = [{"matcher": "*", "hooks": [{"type": "command", "command": HOOK_COMMAND}]}]
    return {"hooks": {name: json.loads(json.dumps(entry)) for name in HOOK_EVENTS}}


def merge_hooks(settings: dict) -> tuple[dict, list[str]]:
    """Add the trace hook to each event once; keep every other setting and hook as is."""
    merged = json.loads(json.dumps(settings))
    hooks = merged.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("'hooks' is not an object")
    added = []
    for name, entries in hooks_config()["hooks"].items():
        current = hooks.setdefault(name, [])
        if not isinstance(current, list):
            raise ValueError(f"hooks.{name} is not a list")
        present = any(isinstance(h, dict) and "traces.py" in str(h.get("command", ""))
                      for e in current if isinstance(e, dict) for h in e.get("hooks", []) or [])
        if not present:
            current.extend(entries)
            added.append(name)
    return merged, added


def write_hooks(path: Path) -> dict:
    settings = {}
    if path.exists():
        settings = json.loads(path.read_text(encoding="utf-8") or "{}")
        if not isinstance(settings, dict):
            raise ValueError(f"{path} is not a JSON object")
    merged, added = merge_hooks(settings)
    if added:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    return {"path": str(path), "added": added}


# ----- tolerant reading -----

def read_jsonl(path: Path, src: str) -> tuple[list[dict], list[dict]]:
    """Objects from a JSONL file, tagged with src and n (line number).

    Corrupt lines become faults and are skipped. An unterminated final line is a write in
    progress and is ignored. Files over READ_LIMIT are read from the tail."""
    faults = []
    try:
        size = path.stat().st_size
        with path.open("rb") as stream:
            if size > READ_LIMIT:
                stream.seek(size - READ_LIMIT)
            data = stream.read(READ_LIMIT)
    except OSError as error:
        return [], [{"src": src, "line": 0, "message": f"unreadable: {error}"}]
    lines = data.split(b"\n")
    lines.pop()  # empty, or a write in progress
    offset = 0
    if size > READ_LIMIT and lines:
        lines.pop(0)
        offset = None
        faults.append({"src": src, "line": 0,
                       "message": f"larger than {READ_LIMIT // (1024 * 1024)} MiB: older lines skipped"})
    records = []
    for number, raw in enumerate(lines, 1):
        try:
            value = json.loads(raw.decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("not an object")
        except (ValueError, UnicodeDecodeError) as error:
            faults.append({"src": src, "line": number if offset is not None else 0,
                           "message": f"{type(error).__name__}: {str(error)[:120]}"})
            continue
        value["src"], value["n"] = src, number
        records.append(value)
    return records, faults


def settle(events: list[dict]) -> list[dict]:
    """Give each event of one source an effective time `t` that never goes backwards.

    Events before the first timestamp take it; later untimed events keep the last one. The
    source's file order is therefore also its time order."""
    first = next((e["ts"] for e in events if isinstance(e.get("ts"), int)), 0)
    current = first
    for event in events:
        ts = event.get("ts")
        if isinstance(ts, int) and ts > current:
            current = ts
        event["t"] = current
    return events


def normalize(rec: dict) -> dict | None:
    event = rec.get("event")
    if not isinstance(event, str) or not event:
        return None
    out = dict(rec)
    out["ts"] = parse_ts(rec.get("ts"))
    for key in ("from", "to", "item", "kind", "run_id", "artifact", "dispatch"):
        value = rec.get(key)
        out[key] = None if value is None else clip(value, 120)
    out["from"] = out["from"] or "unknown"
    out["summary"] = clip(rec.get("summary"), 1000)
    for key in ("duration_ms", "tokens", "round"):
        value = rec.get(key)
        out[key] = value if isinstance(value, int) and not isinstance(value, bool) else None
    return out


def shard_files(base: Path) -> list[Path]:
    root = base / TRACES
    if not root.is_dir() or root.is_symlink():
        return []
    found = []
    for run in sorted(root.iterdir()):
        if run.is_symlink() or not run.is_dir():
            continue
        for path in sorted(run.glob("*.jsonl")):
            if not path.is_symlink() and path.is_file():
                found.append(path)
                if len(found) >= SHARD_LIMIT:
                    return found
    return found


def read_shards(base: Path) -> tuple[list[dict], list[dict]]:
    events, faults = [], []
    for path in shard_files(base):
        src = path.relative_to(base).as_posix()
        records, problems = read_jsonl(path, src)
        faults += problems
        good = []
        for rec in records:
            item = normalize(rec)
            if item is None:
                faults.append({"src": src, "line": rec["n"], "message": "missing event name"})
            else:
                good.append(item)
        events += settle(good)
    return events, faults


# ----- journal adapters -----

def program_events(records: list[dict]) -> list[dict]:
    """The program journal as trace events: one agent lane for each worker role."""
    out, rounds = [], {}

    def add(rec, event, actor, **fields):
        epic = rec.get("epic")
        fields.setdefault("item", epic)
        fields.setdefault("round", rounds.get(epic, 1) if epic else None)
        out.append(adapted(rec, event, actor, "program", "program", **fields))

    for rec in records:
        kind = rec.get("kind")
        if kind == "dispatch":
            add(rec, "agent.start", rec.get("role") or "worker", to="program", kind="dispatch",
                artifact=rec.get("report"), dispatch=rec.get("id"))
        elif kind == "spend":
            seconds = rec.get("seconds")
            add(rec, "agent.stop", rec.get("role") or "worker", to="program",
                kind=rec.get("outcome"), summary=f"{rec.get('outcome')}, exit {rec.get('exit')}",
                duration_ms=int(seconds * 1000) if isinstance(seconds, (int, float)) else None,
                artifact=rec.get("log"))
        elif kind == "expand":
            items = rec.get("items") or []
            add(rec, "message", rec.get("source") or "planner", to="program", kind="plan",
                summary=f"planned {', '.join(map(str, items))}", artifact=rec.get("plan"))
        elif kind == "run":
            add(rec, "message", "runner", to="program", kind=rec.get("action"),
                summary=rec.get("reason"))
        elif kind == "accept":
            add(rec, "gate.result", "acceptance", to="program",
                kind="passed" if rec.get("passed") else "failed",
                summary="acceptance checks " + ("passed" if rec.get("passed") else "failed"))
        elif kind == "audit":
            attention = rec.get("attention") or []
            add(rec, "gate.result", "audit", to="program", kind=rec.get("certification"),
                summary=f"certification {rec.get('certification')}"
                + (f": {', '.join(map(str, attention))}" if attention else ""))
        elif kind == "review":
            add(rec, "gate.result", "reviewer", to="program",
                kind="approved" if rec.get("approved") else "rejected", summary=rec.get("summary"),
                artifact=rec.get("report"))
            if not rec.get("approved") and rec.get("epic"):
                rounds[rec["epic"]] = rounds.get(rec["epic"], 1) + 1
        elif kind == "fix":
            fixed = rec.get("fixed")
            add(rec, "artifact.written" if fixed else "gate.result", "fixer", to="program",
                kind="fixed" if fixed else "fix-failed", artifact=rec.get("log"),
                summary=f"committed {str(fixed)[:12]}" + (f": {rec['summary']}"
                                                         if rec.get("summary") else "")
                if fixed else rec.get("problem"))
        elif kind == "certified":
            add(rec, "gate.result", "audit", to="program", kind="certified",
                summary=f"certified {str(rec.get('revision', ''))[:12]}")
        elif kind in ("stop", "complete"):
            action = rec.get("action")
            event = "human.needed" if action in OWNER_STOPS else "agent.stop"
            add(rec, event, "program", to="owner", kind=action, summary=rec.get("reason"))
        elif kind in ("publish", "archive"):
            add(rec, "artifact.written", "program", kind=kind,
                artifact=rec.get("url") or rec.get("path"),
                summary=f"pull request {rec.get('url')}" if kind == "publish" else
                f"archived; first-pass rate {rec.get('first_pass_rate')}")
        elif kind == "gate":
            add(rec, "human.needed", "program", to="owner", kind="merge-gate",
                summary=f"review and merge {rec.get('url')}")
        elif kind == "merged":
            add(rec, "message", rec.get("by") or "owner", to="program", kind="merged",
                summary=f"merged {str(rec.get('revision', ''))[:12]}")
        elif kind in ("acknowledge", "retry", "freeze"):
            add(rec, "message", "owner", to="program", kind=kind, summary=rec.get("decision"))
        elif kind == "failed":
            add(rec, "gate.result", rec.get("role") or "program", to="program", kind=rec.get("action"),
                summary=rec.get("reason"))
        elif kind == "start":
            add(rec, "message", "program", kind="epic-start",
                summary=f"started {rec.get('epic')} on {rec.get('branch')}")
        else:
            add(rec, "message", "program", kind=kind, summary=rec.get("reason"))
    return out


def runner_events(records: list[dict]) -> list[dict]:
    """A runner journal as trace events. A round is one attempt: 1 plus the item's failures."""
    out, fails, roles = [], {}, {}
    session = None

    def add(rec, event, actor, **fields):
        item = rec.get("item")
        fields.setdefault("item", item)
        fields.setdefault("round", fails.get(item, 0) + 1 if item else None)
        out.append(adapted(rec, event, actor, "runner", session or "runner", **fields))

    for rec in records:
        kind = rec.get("kind")
        if kind == "wake":
            session = rec.get("session") or session
            add(rec, "agent.start", "runner", to="program", kind="wake")
        elif kind == "dispatch":
            roles[rec.get("id")] = rec.get("role") or "worker"
            add(rec, "agent.start", rec.get("role") or "worker", to="runner", kind=rec.get("action"),
                dispatch=rec.get("id"), artifact=rec.get("log"))
        elif kind == "worker-end":
            add(rec, "agent.stop", roles.get(rec.get("dispatch"), "worker"), to="runner",
                kind=rec.get("outcome"), summary=f"{rec.get('outcome')}, exit {rec.get('exit')}",
                dispatch=rec.get("dispatch"))
        elif kind == "run":
            code = rec.get("exit")
            add(rec, "gate.result", "runner", kind="passed" if code == 0 else "failed",
                summary=f"check exit {code}", artifact=rec.get("log"))
        elif kind == "fail":
            add(rec, "gate.result", rec.get("gate") or "runner", to=rec.get("role"),
                kind=rec.get("category"), summary=rec.get("detail") or rec.get("evidence"))
            fails[rec.get("item")] = fails.get(rec.get("item"), 0) + 1
        elif kind == "verified":
            add(rec, "gate.result", "runner", kind="verified", summary="verified on the final revision")
        elif kind == "pause":
            add(rec, "human.needed", "runner", to="owner", kind="paused", summary=rec.get("reason"))
        elif kind == "file":
            add(rec, "artifact.written", "runner", kind="file", artifact=rec.get("path"))
        elif kind == "decision":
            add(rec, "message", "runner", to="trail", kind="decision", summary=rec.get("decision"))
        elif kind == "stop":
            action = rec.get("action")
            add(rec, "human.needed" if action in OWNER_STOPS else "agent.stop", "runner",
                to="program", kind=action, summary=rec.get("reason"))
        else:
            add(rec, "message", "runner", kind=kind,
                summary=rec.get("note") or rec.get("decision") or rec.get("reason"))
    return out


def ledger_events(records: list[dict]) -> list[dict]:
    """Ledger ops as trace events, for teams that record work without the runner."""
    out, fails = [], {}

    def add(rec, event, actor, **fields):
        item = rec.get("item")
        fields.setdefault("item", item)
        fields.setdefault("round", fails.get(item, 0) + 1 if item else None)
        out.append(adapted(rec, event, actor, "ledger", rec.get("session") or "ledger", **fields))

    for rec in records:
        op = rec.get("op")
        role = rec.get("role") or "worker"
        if op == "session-start":
            add(rec, "agent.start", "lead", to="owner", kind="session")
        elif op == "session-stop":
            add(rec, "agent.stop", "lead", to="owner", kind="session", summary=rec.get("handoff"))
        elif op == "start":
            add(rec, "agent.start", role, to="lead", kind="item")
        elif op == "finish":
            code = rec.get("exit")
            add(rec, "gate.result", "gate", kind="passed" if code == 0 else "failed",
                summary=f"check exit {code}", artifact=rec.get("evidence"))
        elif op == "fail":
            add(rec, "gate.result", rec.get("gate") or "gate", to=rec.get("role"),
                kind=rec.get("category"), summary=rec.get("evidence"))
            fails[rec.get("item")] = fails.get(rec.get("item"), 0) + 1
        elif op == "pause":
            add(rec, "human.needed", "lead", to="owner", kind="paused", summary=rec.get("reason"))
        elif op in ("plan", "approve", "drop", "budget", "resume", "lesson", "promote"):
            add(rec, "message", "owner" if op in ("approve", "drop", "budget") else "lead",
                to="lead" if op in ("approve", "drop", "budget") else None, kind=op,
                summary=rec.get("decision") or rec.get("reason") or rec.get("text"))
    return out


def merge(*groups: list[dict]) -> list[dict]:
    """One timeline: by effective time, then source, then line, so each source keeps its order."""
    events = [event for group in groups for event in group]
    events.sort(key=lambda e: (e["t"], e["src"], e["n"]))
    return events


def collect(root: Path) -> dict:
    """Every trace source in the workspace, merged and redacted. Read-only.

    `program` holds the raw program journal records (not redacted) for callers that summarize
    the program themselves."""
    base = Path(root) / WORKSPACE
    faults, groups = [], []
    shards, problems = read_shards(base)
    faults += problems
    groups.append(shards)
    program = base / "program"
    journal = program / "journal.jsonl"
    journal_records = []
    if journal.is_file():
        journal_records, problems = read_jsonl(journal, "program/journal.jsonl")
        faults += problems
        groups.append(settle(program_events(journal_records)))
    states = [(base, "")]
    if program.is_dir():
        states += [(epic / "state", f"program/{epic.name}/state/")
                   for epic in sorted(program.iterdir())
                   if epic.is_dir() and not epic.is_symlink() and (epic / "state").is_dir()]
    for folder, prefix in states:
        runner = folder / "runner" / "journal.jsonl"
        if runner.is_file():
            records, problems = read_jsonl(runner, prefix + "runner/journal.jsonl")
            faults += problems
            groups.append(settle(runner_events(records)))
            continue
        ledger = folder / "evolution.jsonl"
        if ledger.is_file():
            records, problems = read_jsonl(ledger, prefix + "evolution.jsonl")
            faults += problems
            groups.append(settle(ledger_events(records)))
    return {"events": redact_value(merge(*groups)), "faults": redact_value(faults),
            "program": journal_records}


def team(events: list[dict], limit: int = 400) -> dict:
    """Agents, who talked to whom, activity spans and notable points for the viewer."""
    agents, edges, open_spans, spans, points = {}, {}, {}, [], []

    def agent(name, t):
        entry = agents.setdefault(name, {"name": name, "status": "seen", "events": 0, "first": t,
                                         "last": t, "item": None, "parent": None})
        entry["last"] = t
        return entry

    for e in events:
        actor, other, t, kind = e["from"], e.get("to"), e["t"], e["event"]
        other = None if other == actor else other
        me = agent(actor, t)
        me["events"] += 1
        if me["status"] == "waiting" and kind != "human.needed":
            me["status"] = "active"
        if e.get("item"):
            me["item"] = e["item"]
        if other:
            agent(other, t)
        if kind == "agent.start":
            me["status"] = "active"
            if other and not me["parent"]:
                me["parent"] = other
            opened = actor not in open_spans  # a hook and a journal may both report a start
            if opened:
                open_spans[actor] = {"agent": actor, "start": t, "end": None,
                                     "item": e.get("item"), "status": "active",
                                     "kind": e.get("kind")}
                spans.append(open_spans[actor])
            if other and opened:
                key = f"{other}\u2192{actor}"
                edge = edges.setdefault(key, {"from": other, "to": actor, "count": 0, "last": t,
                                              "kind": "dispatch"})
                edge["count"] += 1
                edge["last"] = t
        elif kind == "agent.stop":
            me["status"] = "failed" if e.get("kind") in FAILED_STOPS else "done"
            span = open_spans.pop(actor, None)
            if span:
                span["end"], span["status"] = t, me["status"]
        elif kind == "human.needed":
            me["status"] = "waiting"
            points.append(e)
        elif kind == "gate.result":
            points.append(e)
        if kind == "message" and other and e.get("kind") == "delegate":
            target = agents[other]
            target["status"] = "active"
            target["parent"] = target["parent"] or actor
            if other not in open_spans:
                open_spans[other] = {"agent": other, "start": t, "end": None,
                                     "item": e.get("item"), "status": "active", "kind": "delegate"}
                spans.append(open_spans[other])
        if other and kind in ("message", "gate.result", "human.needed"):
            label = e.get("kind") if kind == "message" else kind.split(".")[0]
            key = f"{actor}\u2192{other}"
            edge = edges.setdefault(key, {"from": actor, "to": other, "count": 0, "last": t,
                                          "kind": label})
            edge["count"] += 1
            edge["last"], edge["kind"] = t, label
    return {"agents": list(agents.values()), "edges": list(edges.values()),
            "spans": spans[-limit:], "points": points[-limit:]}


# ----- command line -----

def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("hooks", help="print or merge the opt-in hook config")
    show.add_argument("--write", action="store_true", help=f"merge into {SETTINGS}")
    commands.add_parser("hook", help="record one hook event from stdin (used by the CLIs)")
    emit = commands.add_parser("emit", help="append one event to this writer's shard")
    emit.add_argument("--event", required=True, choices=EVENTS)
    emit.add_argument("--from", dest="actor", required=True)
    for name in ("to", "item", "kind", "summary", "artifact"):
        emit.add_argument(f"--{name}")
    emit.add_argument("--round", type=int)
    emit.add_argument("--run-id", default=os.environ.get("HARNESS_RUN_ID") or "manual")
    listing = commands.add_parser("list", help="print merged events (read-only)")
    listing.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "hook":
        return hook(sys.stdin, os.environ)
    if args.command == "hooks":
        if not args.write:
            print(json.dumps(hooks_config(), indent=2))
            print(f"\nOpt-in: merge this into {SETTINGS} (Claude Code and Copilot CLI read it),"
                  " or rerun with --write.", file=sys.stderr)
            return 0
        try:
            print(json.dumps(write_hooks(SETTINGS)))
        except (OSError, ValueError) as error:
            print(json.dumps({"error": str(error)}))
            return 2
        return 0
    if args.command == "emit":
        rec = record(args.event, label(args.actor, "agent"), to=args.to and label(args.to, "agent"),
                     item=clip(args.item, 64), kind=clip(args.kind, 40), summary=clip(args.summary),
                     artifact=clip(args.artifact, 200), round=args.round, run_id=clip(args.run_id, 64),
                     source="emit")
        path = append(Path.cwd(), rec["run_id"], rec["from"], str(os.getppid()), rec)
        print(json.dumps({"written": str(path) if path else None, "record": rec}))
        return 0 if path else 1
    data = collect(Path.cwd())
    if args.json:
        print(json.dumps(data))
    else:
        for e in data["events"]:
            stamp = datetime.fromtimestamp(e["t"] / 1000, timezone.utc).strftime("%H:%M:%S")
            arrow = f" \u2192 {e['to']}" if e.get("to") else ""
            print(f"{stamp} {e['event']:<16} {e['from']}{arrow} [{e.get('item') or '-'}] "
                  f"{e.get('kind') or ''} {e.get('summary') or ''}".rstrip())
        for f in data["faults"]:
            print(f"fault {f['src']}:{f['line']}: {f['message']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
