#!/usr/bin/env python3
"""Read-only workspace and ledger viewer on 127.0.0.1. Run from the project root with Python 3.10+."""

import argparse
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.dont_write_bytecode = True  # a viewer must not create files, not even bytecode caches
sys.path.insert(0, str(Path(__file__).resolve().parent))

import decisions  # noqa: E402
import evolution  # noqa: E402

WORKSPACE = "_workspace"
HOST = "127.0.0.1"
LIST_LIMIT = 500
FILE_LIMIT = 256 * 1024
POLL_SECONDS = 1.0
HEARTBEAT_SECONDS = 15.0

SECRET_PATTERNS = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
     "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "[REDACTED]"),
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[REDACTED]"),
    (re.compile(r"""(?i)((?:key|token|secret|password)[\w.-]*["']?\s*[=:]\s*)"""
                r"""("[^"\n]*"|'[^'\n]*'|[^\s,;"']+)"""), r"\1[REDACTED]"),
)


def redact(text: str) -> str:
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_value(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_value(item) for key, item in value.items()}
    return value


def inside(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def reduce_events(events: list) -> evolution.Ledger:
    ledger = evolution.Ledger()
    for event in events:
        ledger.apply(event)
    return ledger


def report_of(ledger: evolution.Ledger) -> tuple[dict, dict | None]:
    return ledger.status(), (ledger.next_report() if ledger.plan is not None else None)


def fault(line: int, error: Exception | str) -> dict:
    message = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
    return {"line": line, "message": message}


def replay_ledger(path: Path) -> dict:
    """Replay the ledger; on any problem report the state reached before the offending line.

    The reducer is not assumed to be transactional, so after a failure the valid prefix is
    replayed again into a fresh Ledger.
    """
    out = {"status": evolution.Ledger().status(), "next": None, "events": 0,
           "ledger_warning": None, "ledger_error": None}
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return out
    except OSError as error:
        out["ledger_error"] = fault(0, f"unreadable: {error}")
        return out
    lines = data.split(b"\n")
    tail = lines.pop()  # bytes after the final newline: empty, or a write in progress
    events, error = [], None
    for number, raw in enumerate(lines, 1):
        try:
            event = json.loads(raw.decode("utf-8"))
            if not isinstance(event, dict):
                raise ValueError("event must be an object")
        except (ValueError, UnicodeDecodeError) as problem:
            error = fault(number, problem)
            break
        events.append(event)
    if error is None and tail:
        try:
            if not isinstance(json.loads(tail.decode("utf-8")), dict):
                raise ValueError("event must be an object")
            out["ledger_warning"] = "last line has no newline yet (write in progress); not applied"
        except (ValueError, UnicodeDecodeError):
            error = fault(len(lines) + 1, "truncated or unparseable final line")

    applied, ledger = len(events), evolution.Ledger()
    for number, event in enumerate(events, 1):
        try:
            ledger.apply(event)
        except Exception as problem:  # noqa: BLE001 - any failure means the replay stops here
            error, applied = fault(number, problem), number - 1
            break
    try:
        if applied < len(events):
            ledger = reduce_events(events[:applied])  # drop any half-applied event
        out["status"], out["next"] = report_of(ledger)
    except Exception as problem:  # noqa: BLE001 - reports cannot show this data
        applied = first_unreportable(events[:applied])
        error = fault(applied + 1, problem) if applied < len(events) else error
        ledger = reduce_events(events[:applied])
        out["status"], out["next"] = report_of(ledger)
    out["events"] = applied
    out["ledger_error"] = error
    return out


def first_unreportable(events: list) -> int:
    """Failure path only: the length of the longest prefix whose reports still work."""
    ledger = evolution.Ledger()
    for count, event in enumerate(events, 1):
        ledger.apply(event)
        try:
            report_of(ledger)
        except Exception:  # noqa: BLE001
            return count - 1
    return len(events)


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


def build_state(root: Path) -> dict:
    root = Path(root)
    base = root / WORKSPACE
    replay = replay_ledger(base / "evolution.jsonl")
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
        "decisions": [],
        "decisions_error": None,
    }
    try:
        rows = decisions.read_rows(base / "decisions.tsv")
        replaced = {row["supersedes"] for row in rows if row["supersedes"]}
        state["decisions"] = [dict(row, superseded=row["id"] in replaced) for row in rows]
    except (ValueError, OSError) as error:
        state["decisions_error"] = str(error)
    verdicts, incomplete, unreadable = read_verdicts(base)
    state["verdicts"], state["incomplete_runs"], state["unreadable_verdicts"] = verdicts, incomplete, unreadable
    state["files"], state["files_capped"] = list_workspace(base)

    attention = []
    nxt = state["next"]
    if nxt:
        attention += [{"kind": "paused", "item": key, "detail": status["items"][key]["reason"]}
                      for key in nxt["paused"]]
        attention += [{"kind": "escalated", "item": key, "detail": status["items"][key]["evidence"]}
                      for key in nxt["escalated"]]
        attention += [{"kind": "approval", "item": gate, "detail": "pending approval"}
                      for gate in nxt["pending_approvals"]]
        if nxt.get("certification") == "not_checked" and nxt["worklist_complete"]:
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
    state["attention"] = attention
    return redact_value(state)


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
    named = ["evolution.jsonl", "decisions.tsv"]
    named += sorted(p.relative_to(base).as_posix() for p in base.glob("evaluations/*/benchmark.json"))
    for name in named:  # watched explicitly so the listing cap cannot hide them
        try:
            info = (base / name).stat()
            extra.append((name, info.st_size, info.st_mtime_ns))
        except OSError:
            extra.append((name, None, None))
    return tuple((f["path"], f["size"], f["mtime"]) for f in files), tuple(extra)


class Handler(BaseHTTPRequestHandler):
    server_version = "harness-viewer"

    def log_message(self, format, *args):  # noqa: A002 - silent: no logging, no writes
        pass

    def reply(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; connect-src 'self'")
        self.end_headers()
        self.wfile.write(body)

    def json(self, payload, code: int = 200) -> None:
        self.reply(code, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

    def missing(self) -> None:
        self.reply(404, b"not found", "text/plain; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in (HOST, "localhost"):  # blocks DNS-rebinding requests
            return self.missing()
        url = urlsplit(self.path)
        root = self.server.root
        if url.path == "/":
            self.reply(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif url.path == "/api/state":
            self.json(build_state(root))
        elif url.path == "/api/file":
            try:
                self.json(read_file(root, parse_qs(url.query).get("path", [""])[0]))
            except (ValueError, OSError):
                self.missing()
        elif url.path == "/events":
            self.stream(root)
        else:
            self.missing()

    def stream(self, root: Path) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        last, beat = None, time.monotonic()
        try:
            while not self.server.stopping.is_set():
                current = signature(root)
                if current != last:
                    last = current
                    self.wfile.write(b"event: state\ndata: " + json.dumps(build_state(root)).encode("utf-8")
                                     + b"\n\n")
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


def make_server(root: Path, port: int = 8765) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((HOST, port), Handler)
    server.daemon_threads = True
    server.root = Path(root)
    server.stopping = threading.Event()
    return server


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>harness viewer</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{color-scheme:dark light;--bg:#14161a;--fg:#e4e6ea;--mut:#9097a3;--card:#1d2026;--line:#2d323b;--ok:#4cc38a;--warn:#e5a93d;--bad:#ef6b6b}
@media (prefers-color-scheme:light){:root{--bg:#f6f7f9;--fg:#1b1e24;--mut:#626a77;--card:#fff;--line:#d9dde3}}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif}
header{padding:10px 18px;border-bottom:1px solid var(--line);display:flex;gap:14px;align-items:baseline}
h1{font-size:16px;margin:0}h2{font-size:14px;margin:0 0 8px;text-transform:uppercase;letter-spacing:.05em;color:var(--mut)}
main{padding:14px 18px;display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(420px,1fr))}
section{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;overflow:auto;max-height:420px}
#attention{position:sticky;top:0;z-index:5;padding:8px 18px;background:var(--card);border-bottom:2px solid var(--ok)}
#attention.alert{border-bottom-color:var(--bad)}#attention div{margin:2px 0}
table{border-collapse:collapse;width:100%}td,th{word-break:break-word;text-align:left;padding:3px 8px 3px 0;vertical-align:top;border-bottom:1px solid var(--line)}
.mut{color:var(--mut)}.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}.sup{text-decoration:line-through;opacity:.6}
.tag{display:inline-block;padding:0 6px;border:1px solid var(--line);border-radius:9px;margin-right:4px;font-size:12px}
.file{cursor:pointer;text-decoration:underline}pre{white-space:pre-wrap;word-break:break-word;margin:6px 0 0;max-height:260px;overflow:auto}
</style></head><body>
<div id="attention"></div>
<header><h1>harness viewer</h1><span id="conn" class="mut">connecting…</span></header>
<main>
<section><h2>Worklist</h2><div id="worklist"></div></section>
<section><h2>Items &amp; retry budgets</h2><div id="items"></div></section>
<section><h2>Per-role scorecard &amp; briefs</h2><div id="roles"></div></section>
<section><h2>M1 verdicts</h2><div id="verdicts"></div></section>
<section><h2>Decision trail</h2><div id="decisions"></div></section>
<section><h2>Workspace</h2><div id="files"></div><pre id="viewer" class="mut"></pre></section>
</main>
<script>
"use strict";
const $ = id => document.getElementById(id);
function el(tag, text, cls, parent) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = String(text);
  if (cls) e.className = cls;
  if (parent) parent.appendChild(e);
  return e;
}
function reset(id) { const e = $(id); e.replaceChildren(); return e; }
function table(parent, head, rows) {
  const t = el("table", null, null, parent), h = el("tr", null, null, el("thead", null, null, t));
  head.forEach(c => el("th", c, null, h));
  const b = el("tbody", null, null, t);
  rows.forEach(r => { const tr = el("tr", null, r.cls, b); r.cells.forEach(c => {
    const td = el("td", null, null, tr);
    if (c instanceof Node) td.appendChild(c); else td.textContent = c === null || c === undefined ? "" : String(c);
  }); });
  if (!rows.length) el("div", "none", "mut", parent);
}
function describe(v) {
  if (v === null || v === undefined) return "";
  if (typeof v !== "object") return String(v);
  if (Array.isArray(v)) return v.map(describe).join("; ");
  return Object.entries(v).map(([k, x]) => k + ": " + describe(x)).join(", ");
}
function render(s) {
  const att = reset("attention");
  att.className = s.attention.length ? "alert" : "";
  if (!s.attention.length) el("div", "Attention: nothing needs you", "ok", att);
  s.attention.forEach(a => el("div", a.kind + (a.item ? " · " + a.item : "") + (a.detail ? " — " + a.detail : ""),
    a.kind === "ledger_warning" ? "warn" : "bad", att));

  const wl = reset("worklist"), n = s.next;
  if (!n) el("div", "No plan recorded.", "mut", wl); else {
    const completion = n.certification === "not_checked" ?
      "worklist_complete: " + n.worklist_complete + " · certification not checked by viewer" :
      "milestone_complete: " + n.milestone_complete;
    el("div", n.verified + "/" + n.planned + " verified · " + completion +
      (n.next ? " · next: " + n.next : ""), n.milestone_complete ? "ok" : "warn", wl);
    if (n.session) el("div", "Lead: " + (n.session.owner || "stopped") +
      " · remaining at last refresh: " + n.session.remaining_seconds + " s", "mut", wl);
    const plan = s.ledger.plan, rows = plan.items.map(k => {
      const it = s.ledger.items[k], unmet = n.blocked[k], dropped = plan.dropped[k];
      return {cells: [k, dropped ? "dropped" : it ? it.action : (unmet ? "blocked" : "runnable"),
        dropped || (unmet ? "needs " + unmet.join(", ") : "")]};
    });
    el("div", n.dropped ? Object.keys(n.dropped).length + " dropped · " +
      n.verified + "/" + n.planned + " active items verified" :
      n.verified + "/" + n.planned + " verified", "mut", wl);
    table(wl, ["item", "status", "decision / blocked by"], rows);
    table(wl, ["gate", "approval"], plan.gates.map(g => ({cells: [g, plan.approved[g] ? "approved: " + plan.approved[g] : "pending"],
      cls: plan.approved[g] ? "ok" : "warn"})));
  }
  const it = reset("items"), lim = s.limits;
  table(it, ["item", "action", "failures/" + lim.max_failures, "attempts (per class /4)", "evidence"],
    Object.entries(s.ledger.items).map(([k, v]) => ({
      cls: v.action === "escalate" || v.action === "paused" ? "bad" : v.action === "done" ? "ok" : "",
      cells: [k, v.action + (v.reason ? " (" + v.reason + ")" : ""), v.failures + "/" + lim.max_failures,
        Object.entries(v.attempts).map(([c, a]) => c + " " + a + "/" + (lim.routes.length)).join(", "), v.evidence]})));

  const ro = reset("roles");
  if (s.roles && Object.keys(s.roles).length)
    table(ro, ["role", "owned", "finished", "first pass", "failures", "classes", "caught by"],
      Object.entries(s.roles).map(([k, v]) => ({cells: [k, describe(v.owned), v.finished, v.first_pass,
        v.failures, describe(v.classes), describe(v.caught_by)]})));
  else el("div", "No role scorecard in this ledger.", "mut", ro);
  if (s.unattributed) el("div", "Unattributed failures: " + s.unattributed, "warn", ro);
  if (s.briefs) Object.entries(s.briefs).forEach(([role, b]) => {
    el("div", "Briefs · " + role, "mut", ro);
    el("div", "active (newest " + lim.brief_limit + "): " + describe(b.active || []), null, ro);
    el("div", "dropped: " + describe(b.dropped || []), "mut", ro);
  });
  const ve = reset("verdicts");
  table(ve, ["run", "decision", "reason", "counts", "slot wins", "judge", "calls", "cost"],
    s.verdicts.map(v => ({cells: [v.run, v.decision, v.reason, describe(v.counts), describe(v.slot_wins),
      describe(v.judge_slot_wins), v.calls, v.cost_usd]})));
  s.unreadable_verdicts.forEach(u => el("div", "unreadable: " + u.run + " — " + u.error, "bad", ve));
  s.incomplete_runs.forEach(r => el("div", "incomplete (no benchmark.json): " + r, "warn", ve));

  const de = reset("decisions");
  if (s.decisions_error) el("div", s.decisions_error, "bad", de);
  table(de, ["id", "ts", "item", "decision", "why", "result", "supersedes"],
    s.decisions.slice().reverse().map(d => ({cls: d.superseded ? "sup" : "",
      cells: [d.id, d.ts, d.item, d.decision, d.why, d.result, d.supersedes]})));

  const fi = reset("files");
  table(fi, ["file", "size", "modified"], s.files.map(f => {
    const a = el("span", f.path, "file");
    a.onclick = () => openFile(f.path);
    return {cells: [a, f.size, new Date(f.mtime * 1000).toLocaleString()]};
  }));
  if (s.files_capped) el("div", "listing capped", "mut", fi);
}
async function openFile(path) {
  const v = $("viewer");
  try {
    const r = await fetch("/api/file?path=" + encodeURIComponent(path));
    v.textContent = r.ok ? (await r.json()).content : "cannot show this file";
  } catch (e) { v.textContent = "cannot show this file"; }
}
async function poll() {
  try { render(await (await fetch("/api/state")).json()); $("conn").textContent = "polling"; }
  catch (e) { $("conn").textContent = "offline"; }
}
if (window.EventSource) {
  const es = new EventSource("/events");
  es.addEventListener("state", e => { $("conn").textContent = "live"; render(JSON.parse(e.data)); });
  es.onerror = () => { $("conn").textContent = "reconnecting…"; };
  setInterval(() => { if (es.readyState !== 1) poll(); }, 5000);
} else { poll(); setInterval(poll, 3000); }
</script></body></html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1 (0 picks a free one)")
    args = parser.parse_args()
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
