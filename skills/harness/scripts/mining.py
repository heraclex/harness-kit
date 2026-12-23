#!/usr/bin/env python3
"""Evolution mining (M4). Run from the project root with Python 3.10+.

`history` turns ledger failures, git reverts and owner-exported observations into
deduplicated candidates grouped by (class, role). `table` prints the rule <->
enforcer table. `transcripts` (explicit opt-in) extracts signals from the active
project's transcripts, which are untrusted data, and `triage` filters proposals
written from those signals. Nothing here edits the harness: every output goes to
_workspace/mining/ and waits for the owner.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import evolution  # noqa: E402
from visualizer import redact  # noqa: E402

HOME = Path("_workspace/mining")
CANDIDATES = HOME / "candidates.json"
PENDING = HOME / "pending.json"
SIGNALS = HOME / "signals.json"
BACKLOG = HOME / "backlog.json"
TRIAGE = HOME / "triage.json"
LADDER = ("architecture", "types", "lint-or-hook", "behavior-test", "scoped-brief")
MARKERS = ("<!-- harness-kit:rules -->", "<!-- /harness-kit:rules -->")
TEXT_LIMIT = 300
RULE_LIMIT = 200
SHA = re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{7,64}\b")
VOLATILE = (
    (SHA, "a commit hash"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}\b"), "a date"),
    (re.compile(r"(?:^|[\s`'\"(])(?:/Users/|/home/|/tmp/|/var/|[A-Za-z]:\\)"), "an absolute path"),
    (re.compile(r"\b[\w./-]+\.\w+:\d+\b"), "a line number"),
)
CORRECTION = re.compile(
    r"(?i)^\W*(?:no\b|nope\b|wrong\b|stop\b|don'?t\b|do not\b|instead\b|actually\b|"
    r"that'?s not\b|that is not\b|not like that\b|why did you\b|please (?:don'?t|do not|stop)\b|"
    r"you (?:forgot|missed|didn'?t|did not|should(?:n'?t)?|need to)\b)")
SKIPPED = re.compile(
    r"(?i)--no-verify|\|\|\s*true\b|\bskip(?:ped|ping)?\s+(?:the\s+|all\s+)?"
    r"(?:tests?|checks?|lint(?:ing)?|verification|hooks?|ci)\b|\bSKIP_[A-Z_]*=|--skip-[a-z-]+|"
    r"\bpytest\b[^\n]*\s-k\s|@(?:unittest\.)?skip\b|\.skip\(")
COMMAND = re.compile(r"`([^`\n]{2,200})`")
COMMAND_START = re.compile(
    r"^(?:\./|python3?\b|pip3?\b|uv\b|poetry\b|npm\b|npx\b|pnpm\b|yarn\b|node\b|make\b|pytest\b|"
    r"go\b|cargo\b|bundle\b|rake\b|mvn\b|gradle\b|dotnet\b|docker\b|bash\b|sh\b|just\b|tox\b|"
    r"ruff\b|mypy\b|eslint\b|tsc\b)")


def digest(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:16]


def clean(text: str) -> str:
    """Untrusted text as data: secrets and commit hashes removed, one line, bounded."""
    text = SHA.sub("<sha>", redact(str(text)))
    text = " ".join(text.split())
    return text if len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT - 1] + "…"


def load(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) != set(default):
        raise ValueError(f"{path}: unexpected format")
    return value


def save(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temp, path)


def git(*args: str) -> str | None:
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else None


# ----- M4a: repository and ledger history -----

def ledger_history() -> tuple[evolution.Ledger, list[dict], set[str], set[tuple[str, str]]]:
    """Replay the validated ledger in order so escapes are judged against what came before."""
    ledger = evolution.Ledger()
    ledger.load()
    roles: dict[str, str] = {}
    lessons: set[tuple[str, str]] = set()
    promoted: set[str] = set()
    incidents = []
    if evolution.LOG.exists():
        for line in evolution.LOG.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            op = event["op"]
            if op == "start":
                roles[event["item"]] = event.get("role") or ""
            elif op == "lesson":
                lessons.add((event["category"], event["role"]))
            elif op == "promote":
                promoted.add(event["category"])
            elif op == "fail":
                category, item = event["category"], event["item"]
                role = event.get("role") or roles.get(item) or "unattributed"
                escape = ("promotion" if category in promoted
                          else "lesson" if (category, role) in lessons else "")
                # One incident per item and class: retries of one defect are duplicate reports.
                incidents.append({"key": digest("ledger", category, role, item, escape),
                                  "class": category, "role": role, "item": item,
                                  "source": "ledger", "evidence": clean(event["evidence"]),
                                  "escape": escape})
    return ledger, incidents, promoted, lessons


def trailer(message: str, name: str) -> str:
    found = re.search(rf"(?mi)^(?:harness-)?{name}:\s*([a-z][a-z0-9-]{{0,63}})\s*$", message)
    return found.group(1) if found else ""


def git_incidents(since: str | None) -> list[dict]:
    log = git("log", "--format=%H%x1f%B%x1e", f"{since}..HEAD" if since else "HEAD")
    if log is None:
        return []
    incidents = []
    for record in log.split("\x1e"):
        if "\x1f" not in record:
            continue
        _, message = record.strip().split("\x1f", 1)
        reverted = re.search(r"This reverts commit ([0-9a-f]{7,64})", message)
        if not reverted:
            continue
        category = trailer(message, "class") or "revert"
        role = trailer(message, "role") or "unattributed"
        item = "revert-" + digest(reverted.group(1))
        incidents.append({"key": digest("git", reverted.group(1)), "class": category,
                          "role": role, "item": item, "source": "git",
                          "evidence": clean(message.strip().splitlines()[0]), "escape": ""})
    return incidents


def observed_incidents(path: Path) -> list[dict]:
    """Owner-exported observations such as review comments, one JSON object per line."""
    incidents = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        entry = json.loads(line)
        role = (entry.get("role") or "unattributed") if isinstance(entry, dict) else None
        if (role is None or not evolution.is_slug(entry.get("class"))
                or not evolution.is_slug(role) or not evolution.is_text(entry.get("item"))
                or not evolution.is_text(entry.get("evidence"))):
            raise ValueError(f"{path}:{number}: need class, item, evidence and optional role")
        incidents.append({"key": digest("observed", entry["class"], role, entry["item"]),
                          "class": entry["class"], "role": role, "item": clean(entry["item"]),
                          "source": clean(entry.get("source") or "observation"),
                          "evidence": clean(entry["evidence"]), "escape": ""})
    return incidents


def advice(incidents: list[dict]) -> dict:
    escapes = {incident["escape"] for incident in incidents}
    if "promotion" in escapes:
        return {"reason": "escape after promotion", "ladder": ["repair-enforcer", *LADDER[:-1]],
                "next": "the promoted check let this class through: repair or extend the "
                        "enforcer and promote again; never fall back to prose"}
    if "lesson" in escapes:
        return {"reason": "escape after lesson", "ladder": list(LADDER[:-1]),
                "next": "the brief did not prevent a repeat: climb the ladder to a check"}
    items = len({incident["item"] for incident in incidents})
    return {"reason": f"{items} distinct occurrences", "ladder": list(LADDER),
            "next": "take the highest rung that makes the defect impossible; "
                    "a scoped brief is the last resort"}


def role_rates(roles: dict) -> dict:
    def rate(part: int, whole: int) -> float | None:
        return round(part / whole, 3) if whole else None

    return {role: {"owned": stats["owned"], "finished": stats["finished"],
                   "failures": stats["failures"],
                   "failures_per_item": rate(stats["failures"], stats["owned"]),
                   "first_pass_rate": rate(stats["first_pass"], stats["finished"])}
            for role, stats in sorted(roles.items())}


def compare(cards: dict, baseline: dict) -> dict:
    if "scorecards" in baseline:
        before = baseline["scorecards"]
    elif "roles" in baseline:
        before = role_rates(baseline["roles"])
    else:
        raise ValueError("baseline must be a mining history report or an evolution status")
    result = {}
    for role in sorted(set(cards) | set(before)):
        row = {}
        for metric in ("failures_per_item", "first_pass_rate"):
            now = cards.get(role, {}).get(metric)
            then = before.get(role, {}).get(metric)
            change = round(now - then, 3) if now is not None and then is not None else None
            row[metric] = {"now": now, "baseline": then, "change": change}
        result[role] = row
    return result


def history(since: str | None, observations: Path | None, baseline: Path | None) -> dict:
    ledger, incidents, _, _ = ledger_history()
    incidents += git_incidents(since)
    if observations:
        incidents += observed_incidents(observations)
    groups: dict[tuple[str, str], dict[str, dict]] = {}
    for incident in incidents:
        groups.setdefault((incident["class"], incident["role"]), {})[incident["key"]] = incident
    store = load(CANDIDATES, {"candidates": {}})
    # One-offs wait here so a later run (`--since`, a new observations file) can pair them.
    waiting = load(PENDING, {"pending": {}})
    added, updated, one_offs, held = [], [], [], False
    for (category, role), found in sorted(groups.items()):
        cid = f"{category}/{role}"
        current = store["candidates"].get(cid)
        if current is None:
            earlier = {incident["key"]: incident for incident in waiting["pending"].get(cid, [])}
            listed = list({**earlier, **found}.values())
            if len({i["item"] for i in listed}) < 2 and not any(i["escape"] for i in listed):
                one_offs.append(cid)
                if set(found) - set(earlier):
                    waiting["pending"][cid] = listed
                    held = True
                continue
            if waiting["pending"].pop(cid, None) is not None:
                held = True
            store["candidates"][cid] = {"id": cid, "class": category, "role": role,
                                        "status": "proposed", "incidents": listed,
                                        **advice(listed)}
            added.append(cid)
            continue
        known = {incident["key"] for incident in current["incidents"]}
        fresh = [incident for key, incident in found.items() if key not in known]
        if fresh:
            current["incidents"] += fresh
            current.update(advice(current["incidents"]))
            updated.append(cid)
    if added or updated:
        save(CANDIDATES, store)
    if held:
        save(PENDING, waiting)
    cards = role_rates(ledger.role_report())
    report = {"added": added, "updated": updated, "candidates": len(store["candidates"]),
              "incidents": sum(len(found) for found in groups.values()),
              "one_offs": len(one_offs), "pending": len(waiting["pending"]), "scorecards": cards,
              "backlog": len(load(BACKLOG, {"items": {}})["items"]),
              "file": str(CANDIDATES)}
    if baseline:
        report["comparison"] = compare(cards, json.loads(baseline.read_text(encoding="utf-8")))
    return report


def cell(text: str) -> str:
    return clean(text).replace("|", "\\|")


def rules_table() -> str:
    ledger = evolution.Ledger()
    ledger.load()
    rows = []
    for category, pattern in sorted(ledger.classes.items()):
        if pattern.enforcer:
            command = cell(" ".join(pattern.enforcer))
            rows.append(f"| `{category}` | any | (enforced) | `{command}` |")
    for (category, role), event in sorted(ledger.lessons.items()):
        pattern = ledger.classes.get(category)
        recurring = pattern is not None and pattern.state in ("repeated", "regressed")
        enforcer = "**missing: recurring, promote it**" if recurring else "none"
        rows.append(f"| `{category}` | {role} | {cell(event['rule'])} | {enforcer} |")
    if not rows:
        rows.append("| (none yet) | | | |")
    return "\n".join([MARKERS[0], "| Class | Role | Rule | Enforcer |", "|---|---|---|---|",
                      *rows, MARKERS[1]])


def check_table(path: Path, table: str) -> str | None:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    start, end = text.find(MARKERS[0]), text.find(MARKERS[1])
    if start < 0 or end < start:
        return f"{path}: no rules table between {MARKERS[0]} and {MARKERS[1]}"
    if text[start:end + len(MARKERS[1])] != table:
        return f"{path}: rules table is stale; replace it with the output of `mining.py table`"
    return None


# ----- M4b: transcript mining (explicit opt-in) -----

def blocks(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def flatten(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def events(line: dict) -> list[tuple[str, str, dict]]:
    """Normalize Claude Code, Copilot CLI and plain transcripts to (speaker, text, tool input)."""
    kind = line.get("type")
    if kind in ("user", "assistant") and isinstance(line.get("message"), dict):
        if line.get("isMeta"):
            return []
        found = []
        for block in blocks(line["message"].get("content")):
            if block.get("type") == "text":
                found.append(("operator" if kind == "user" else "agent", block.get("text", ""), {}))
            elif block.get("type") == "tool_use":
                tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                found.append(("tool", f"{block.get('name', '')} {flatten(tool_input)}", tool_input))
        return found
    data = line.get("data") if isinstance(line.get("data"), dict) else {}
    if kind == "user.message":
        return [("operator", flatten(data.get("content", "")), {})]
    if kind == "assistant.message":
        found = [("agent", flatten(data.get("content", "")), {})]
        for request in data.get("toolRequests") or []:
            if isinstance(request, dict):
                arguments = request.get("arguments") if isinstance(request.get("arguments"), dict) else {}
                found.append(("tool", f"{request.get('name', '')} {flatten(arguments)}", arguments))
        return found
    if kind == "tool.execution_start":
        arguments = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
        return [("tool", f"{data.get('toolName', '')} {flatten(arguments)}", arguments)]
    if line.get("speaker") in ("operator", "agent", "tool") and isinstance(line.get("text"), str):
        tool_input = line.get("input") if isinstance(line.get("input"), dict) else {}
        return [(line["speaker"], line["text"], tool_input)]
    return []


def inside(path: str, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(root)
        return True
    except (OSError, ValueError):
        return False


def project_skills() -> set[str]:
    found = set()
    for base in (".claude/skills", ".github/skills", "skills"):
        for skill in Path(base).glob("*/SKILL.md"):
            found.add(skill.parent.name)
    return found


def directories(line: dict) -> list[str]:
    """Working directories a transcript line records (Claude Code, Copilot CLI or plain)."""
    found = [line["cwd"]] if isinstance(line.get("cwd"), str) else []
    data = line.get("data") if isinstance(line.get("data"), dict) else {}
    context = data.get("context") if isinstance(data.get("context"), dict) else {}
    if line.get("type") == "session.start":
        found += [context[key] for key in ("cwd", "gitRoot") if isinstance(context.get(key), str)]
    return found


def mine_file(path: Path, root: Path, skills: set[str]) -> tuple[list[dict], dict, str | None]:
    signals, used = [], {"agents": set(), "skills": set()}
    operator_turns = 0
    name = path.name
    lines = []
    for number, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if isinstance(line, dict):
            lines.append((number, line))
    folders = [folder for _, line in lines for folder in directories(line)]
    if not folders:
        return [], used, "no working directory recorded, so the project cannot be confirmed"
    if not all(inside(folder, root) for folder in folders):
        return [], used, "transcript belongs to another project"
    for number, line in lines:
        for speaker, text, tool_input in events(line):
            where = f"{name}#{number}"
            for key in ("subagent_type", "agent_type"):
                if isinstance(tool_input.get(key), str):
                    used["agents"].add(tool_input[key])
            if isinstance(tool_input.get("skill"), str):
                used["skills"].add(tool_input["skill"])
            for skill in skills:
                if f"/{skill}/SKILL.md" in text and speaker != "operator":
                    used["skills"].add(skill)
            if speaker == "operator":
                operator_turns += 1
                if operator_turns > 1 and CORRECTION.search(text):
                    signals.append({"kind": "correction", "text": text, "where": where})
                for command in COMMAND.findall(text):
                    if COMMAND_START.search(command.strip()):
                        signals.append({"kind": "discovered-command", "text": command.strip(),
                                        "where": where})
                for skill in sorted(skills - used["skills"]):
                    if re.search(rf"(?i)(?:^|[\s`'\"(])/{re.escape(skill)}\b|"
                                 rf"\b{re.escape(skill)} skill\b|\bskill:? {re.escape(skill)}\b",
                                 text):
                        signals.append({"kind": "missed-trigger", "text": f"operator had to "
                                        f"invoke the {skill} skill", "route": skill,
                                        "where": where})
            else:
                for match in SKIPPED.finditer(text):
                    start = text.rfind("\n", 0, match.start()) + 1
                    end = text.find("\n", match.end())
                    signals.append({"kind": "skipped-check",
                                    "text": text[start:end if end >= 0 else None],
                                    "where": where})
    return signals, used, None


def transcripts(paths: list[Path], skills: set[str]) -> dict:
    root = Path.cwd().resolve()
    store = load(SIGNALS, {"signals": {}, "used": {"agents": [], "skills": []}, "files": []})
    skills = skills | project_skills()
    added, skipped, mined = [], [], 0
    for path in paths:
        content = hashlib.sha256(path.read_bytes()).hexdigest()
        if content in store["files"]:
            skipped.append({"file": path.name, "reason": "already mined"})
            continue
        found, used, refused = mine_file(path, root, skills)
        if refused:
            skipped.append({"file": path.name, "reason": refused})
            continue
        mined += 1
        store["files"].append(content)
        for kind in ("agents", "skills"):
            store["used"][kind] = sorted(set(store["used"][kind]) | used[kind])
        for signal in found:
            text = clean(signal["text"])
            sid = "s-" + digest(signal["kind"], text.lower())
            entry = store["signals"].get(sid)
            if entry is None:
                entry = store["signals"][sid] = {"id": sid, "kind": signal["kind"], "text": text,
                                                 "route": signal.get("route"), "count": 0,
                                                 "where": []}
                added.append(sid)
            entry["count"] += 1
            if len(entry["where"]) < 5:
                entry["where"].append(signal["where"])
    if mined:
        save(SIGNALS, store)
    kinds: dict[str, int] = {}
    for entry in store["signals"].values():
        kinds[entry["kind"]] = kinds.get(entry["kind"], 0) + 1
    return {"mined": mined, "added": added, "skipped": skipped, "signals": kinds,
            "used": store["used"], "file": str(SIGNALS)}


def triage(proposals_path: Path, routes: list[str]) -> dict:
    store = load(SIGNALS, {"signals": {}, "used": {"agents": [], "skills": []}, "files": []})
    if not store["files"]:
        raise ValueError("no mined transcripts: run `mining.py transcripts --opt-in` first")
    proposals = json.loads(proposals_path.read_text(encoding="utf-8"))
    if not isinstance(proposals, list):
        raise ValueError("proposals must be a JSON list")
    used = set(store["used"]["agents"]) | set(store["used"]["skills"]) | set(routes)
    backlog = load(BACKLOG, {"items": {}})
    accepted, rejected, enforce, seen = [], [], [], {}
    for number, proposal in enumerate(proposals, 1):
        if not isinstance(proposal, dict):
            rejected.append({"id": f"#{number}", "reasons": ["not an object"]})
            continue
        pid = proposal.get("id") if evolution.is_text(proposal.get("id")) else f"#{number}"
        reasons = []
        cited = proposal.get("signals")
        if not isinstance(cited, list) or not cited:
            reasons.append("cites no mined signal")
        elif any(sid not in store["signals"] for sid in cited):
            reasons.append("cites an unknown signal")
        trigger, action = proposal.get("trigger"), proposal.get("action")
        route = proposal.get("route")
        if not (evolution.is_text(trigger) and evolution.is_text(action)):
            reasons.append("needs a trigger and an action, or it will not change behavior")
        else:
            text = f"{trigger} {action}"
            if len(trigger) + len(action) > RULE_LIMIT:
                reasons.append(f"longer than {RULE_LIMIT} characters")
            if redact(text) != text:
                reasons.append("contains a secret-like value")
            for pattern, what in VOLATILE:
                if pattern.search(text):
                    reasons.append(f"will not hold in six months: mentions {what}")
        if not evolution.is_text(route) or route not in used:
            reasons.append(f"routes to {route!r}, which this run did not use")
        if type(proposal.get("checkable")) is not bool:
            reasons.append("say whether it is mechanically checkable")
        if not reasons:
            key = digest(route, " ".join(trigger.lower().split()), " ".join(action.lower().split()))
            if key in seen:
                reasons.append(f"duplicate of {seen[key]}")
            seen.setdefault(key, pid)
        if reasons:
            rejected.append({"id": pid, "reasons": reasons})
            continue
        entry = {"id": pid, "route": route, "trigger": clean(trigger), "action": clean(action),
                 "signals": cited}
        if proposal["checkable"]:
            backlog["items"].setdefault(key, entry)
            enforce.append(entry)
        else:
            accepted.append(dict(entry, status="pending-owner"))
    if enforce:
        save(BACKLOG, backlog)
    result = {"accepted": accepted, "rejected": rejected, "enforcer_backlog": enforce}
    save(TRIAGE, result)
    return dict(result, file=str(TRIAGE))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    mine = commands.add_parser("history", help="mine the ledger and git reverts (M4a)")
    mine.add_argument("--since", help="only git commits after this revision")
    mine.add_argument("--observations", type=Path,
                      help="JSON lines with class, item, evidence and optional role and source")
    mine.add_argument("--baseline", type=Path,
                      help="an earlier history report or `evolution.py status` output")
    table = commands.add_parser("table", help="print the rule <-> enforcer table")
    table.add_argument("--check", type=Path, help="exit 1 if this file's table is stale")
    talk = commands.add_parser("transcripts", help="mine transcripts (M4b, explicit opt-in)")
    talk.add_argument("--opt-in", action="store_true", dest="opt_in")
    talk.add_argument("--skills", default="", help="comma-separated skill names to watch")
    talk.add_argument("files", nargs="+", type=Path)
    sort = commands.add_parser("triage", help="filter proposals written from mined signals")
    sort.add_argument("proposals", type=Path)
    sort.add_argument("--route", action="append", default=[],
                      help="an agent or skill used in the run that transcripts do not show")
    args = parser.parse_args()
    if args.command == "history":
        result = history(args.since, args.observations, args.baseline)
    elif args.command == "table":
        rendered = rules_table()
        if args.check:
            problem = check_table(args.check, rendered)
            if problem:
                print(problem, file=sys.stderr)
                return 1
        print(rendered)
        return 0
    elif args.command == "transcripts":
        if not args.opt_in:
            parser.error("transcript mining is opt-in: pass --opt-in for this project's transcripts")
        skills = {name.strip() for name in args.skills.split(",") if name.strip()}
        result = transcripts(args.files, skills)
    else:
        result = triage(args.proposals, args.route)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"mining: {error}")
