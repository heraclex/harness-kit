#!/usr/bin/env python3
"""Append-only decision trail. Run from the project root with Python 3.10+."""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # e.g. Windows: appends are still fsynced, just not locked
    fcntl = None

TRAIL = Path("_workspace/decisions.tsv")
COLUMNS = ("id", "ts", "phase", "item", "decision", "why", "evidence", "result", "supersedes")
HEADER = "\t".join(COLUMNS)
FORMULA_PREFIXES = ("=", "+", "-", "@")


def sanitize(value: str) -> str:
    for char in ("\t", "\r", "\n"):
        value = value.replace(char, " ")
    if value != "-" and value.startswith(FORMULA_PREFIXES):  # a lone "-" is the empty-item marker
        return "'" + value
    return value


def read_rows(path: Path) -> list[dict]:
    """Return all complete rows; a missing file is empty and a truncated last line is ignored."""
    path = Path(path)
    if not path.exists():
        return []
    return parse_rows(path.read_bytes().decode("utf-8", errors="replace"))


def parse_rows(text: str) -> list[dict]:
    """Parse a single snapshot, including when the auditor has already read it."""
    lines = text.split("\n")
    lines.pop()  # text after the final newline is empty or a truncated line
    rows = []
    for number, line in enumerate(lines, 1):
        if number == 1:
            if line != HEADER:
                raise ValueError("line 1: unexpected header")
            continue
        cells = line.split("\t")
        if len(cells) != len(COLUMNS):
            raise ValueError(f"line {number}: expected {len(COLUMNS)} columns, found {len(cells)}")
        row = dict(zip(COLUMNS, cells))
        if not row["id"].isdigit():
            raise ValueError(f"line {number}: invalid id {row['id']!r}")
        rows.append(row)
    return rows


def append_row(path: Path, values: dict) -> dict:
    """Append one row under an exclusive lock; the id is assigned while the lock is held."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab+") as handle:
        if fcntl:
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.seek(0)
            data = handle.read()
            if data and not data.endswith(b"\n"):
                raise ValueError("last line is truncated; repair the file manually")
            rows = []
            if data:
                scratch = data.decode("utf-8", errors="replace")
                if scratch.split("\n", 1)[0] != HEADER:
                    raise ValueError("unexpected header; refusing to append")
                rows = read_rows(path)
            supersedes = values.get("supersedes")
            if supersedes is not None and supersedes not in {row["id"] for row in rows}:
                raise ValueError(f"--supersedes {supersedes}: no such id")
            row = {
                "id": str(int(rows[-1]["id"]) + 1 if rows else 1),
                "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                **{key: sanitize(values.get(key) or "") for key in COLUMNS[2:]},
            }
            line = "\t".join(row[key] for key in COLUMNS) + "\n"
            if not data:
                line = HEADER + "\n" + line
            handle.write(line.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_UN)
    return row


def required(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be blank")
    return value


def table(rows: list[dict]) -> str:
    columns = ("id", "ts", "phase", "item", "decision", "why", "result", "supersedes")
    cells = [columns] + [tuple(row[key] for key in columns) for row in rows]
    widths = [max(len(cell) for cell in column) for column in zip(*cells)]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(line, widths)).rstrip() for line in cells)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="append a decision")
    for name in ("phase", "item", "decision", "why"):
        add.add_argument(f"--{name}", type=required, required=True)
    add.add_argument("--evidence", default="")
    add.add_argument("--result", default="")
    add.add_argument("--supersedes")
    session = commands.add_parser("session", help="append a session-start marker")
    session.add_argument("--note", type=required, required=True)
    show = commands.add_parser("list", help="show the trail (read-only)")
    show.add_argument("--item")
    show.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "list":
            item = None if args.item is None else sanitize(args.item)
            rows = [r for r in read_rows(TRAIL) if item in (None, r["item"])]
            print(json.dumps(rows, indent=2) if args.json else table(rows))
        elif args.command == "session":
            values = {"phase": "session", "item": "-", "decision": "start", "why": args.note}
            print(json.dumps(append_row(TRAIL, values)))
        else:
            values = {k: v for k, v in vars(args).items() if k != "command"}
            print(json.dumps(append_row(TRAIL, values)))
    except (ValueError, OSError) as error:
        sys.exit(f"decisions: {error}")


if __name__ == "__main__":
    main()
