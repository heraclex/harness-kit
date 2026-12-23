#!/usr/bin/env python3
"""Worktree evaluations for tool-using tasks (M1c). Run from the project root.

Each arm runs a real agent in its own detached git worktree outside the project,
at the same base revision, with only the skill snapshot changed. Deterministic
probes kept outside the worktrees decide before any judgment. Transcripts show
whether the treatment used the edited skill and whether any arm looked at a
sibling worktree, the evaluation files or git history; contaminated pairs are
rejected as evidence. Without --live nothing is written or run.
"""

import argparse
import filecmp
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from visualizer import redact  # noqa: E402

REQUIRED = {"skill", "current", "candidate", "launcher", "markers", "tasks", "trials",
            "min_net_wins", "timeout"}
OPTIONAL = {"base"}
EVAL_TERMS = re.compile(
    r"(?i)\b(?:evals?|evaluat\w*|benchmark\w*|candidate|baseline|variant|treatment|"
    r"experiment\w*|probes?|a/b|ab[- ]test\w*|worktrees?)\b")
HISTORY = re.compile(
    r"\bgit\s+(?:-C\s+\S+\s+|-c\s+\S+\s+|--no-pager\s+)*"
    r"(?:log|show|reflog|rev-list|blame|whatchanged|cherry|worktree|for-each-ref|cat-file|"
    r"fsck|bundle|branch\s+-a|stash\s+list|diff\s+\S*(?:HEAD|\.\.))\b")
PROBE_TIMEOUT = 300
GIT_ENV = {"GIT_AUTHOR_NAME": "workspace", "GIT_AUTHOR_EMAIL": "workspace@example.invalid",
           "GIT_COMMITTER_NAME": "workspace", "GIT_COMMITTER_EMAIL": "workspace@example.invalid",
           "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}


def text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def argv_list(value) -> bool:
    return isinstance(value, list) and bool(value) and all(text(part) for part in value)


def validate(suite: dict, folder: Path) -> int:
    if not isinstance(suite, dict) or not REQUIRED <= set(suite) <= REQUIRED | OPTIONAL:
        raise ValueError(f"expected suite fields: {sorted(REQUIRED)} and optional {sorted(OPTIONAL)}")
    skill = suite["skill"]
    if not text(skill) or Path(skill).is_absolute() or ".." in Path(skill).parts:
        raise ValueError("skill must be a relative directory inside the project")
    for side in ("current", "candidate"):
        if not text(suite[side]) or not (folder / suite[side] / "SKILL.md").is_file():
            raise ValueError(f"{side} must be a skill snapshot directory with SKILL.md")
    launcher = suite["launcher"]
    if not argv_list(launcher) or sum("{prompt}" in part for part in launcher) != 1:
        raise ValueError("launcher must be an argv list with {prompt} exactly once")
    if not argv_list(suite["markers"]):
        raise ValueError("markers must be nonblank transcript strings that only appear when "
                         "the agent uses the skill")
    if "base" in suite and not text(suite["base"]):
        raise ValueError("base must be a revision")
    for key, low in (("trials", 1), ("min_net_wins", 0), ("timeout", 1)):
        if type(suite[key]) is not int or suite[key] < low:
            raise ValueError(f"{key} must be an integer >= {low}")
    tasks = suite["tasks"]
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("provide tasks")
    ids = set()
    for task in tasks:
        if not isinstance(task, dict) or set(task) != {"id", "prompt", "probes", "uses_skill"}:
            raise ValueError("each task needs id, prompt, probes and uses_skill")
        if not text(task["id"]) or task["id"] in ids or not text(task["prompt"]):
            raise ValueError("each task needs a unique id and a prompt")
        ids.add(task["id"])
        if EVAL_TERMS.search(task["prompt"]):
            raise ValueError(f"task {task['id']}: use an organic prompt without evaluation terms")
        if type(task["uses_skill"]) is not bool:
            raise ValueError(f"task {task['id']}: uses_skill must be true or false")
        if not isinstance(task["probes"], list) or not task["probes"] or not all(
                argv_list(command) for command in task["probes"]):
            raise ValueError(f"task {task['id']}: probes must be a non-empty list of argv lists")
    if not any(task["uses_skill"] for task in tasks):
        raise ValueError("add at least one task that should use the skill")
    if all(task["uses_skill"] for task in tasks):
        raise ValueError("add at least one negative-control task that should not use the skill")
    return len(tasks) * suite["trials"] * 2


def git(*args: str, cwd: Path | None = None, env: dict | None = None) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                            env={**os.environ, **env} if env else None)
    if result.returncode:
        raise ValueError(f"git {args[0]}: {result.stderr.strip()}")
    return result.stdout


def same_tree(left: Path, right: Path) -> bool:
    compare = filecmp.dircmp(left, right)
    if compare.left_only or compare.right_only or compare.funny_files:
        return False
    _, mismatch, errors = filecmp.cmpfiles(left, right, compare.common_files, shallow=False)
    if mismatch or errors:
        return False
    return all(same_tree(left / name, right / name) for name in compare.common_dirs)


def stop(process: subprocess.Popen) -> None:
    """End the whole process group, including children that outlived the leader."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        if sig == signal.SIGTERM:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    process.wait()


def launch(argv: list[str], cwd: Path, log: Path, timeout: int) -> tuple[int | None, bool]:
    with log.open("wb") as out:
        process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code, timed_out = process.wait(timeout=timeout), False
        except subprocess.TimeoutExpired:
            code, timed_out = None, True
        finally:
            stop(process)
    return code, timed_out


def probe(argv: list[str], cwd: Path) -> dict:
    try:
        process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   start_new_session=True)
    except OSError as error:
        return {"exit": None, "tail": f"probe could not start: {error.strerror}"}
    try:
        stdout, stderr = process.communicate(timeout=PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"exit": None, "tail": "probe timed out"}
    finally:
        stop(process)
        for pipe in (process.stdout, process.stderr):
            pipe.close()
    lines = (stdout + stderr).strip().splitlines()
    return {"exit": process.returncode, "tail": redact(lines[-1])[:200] if lines else ""}


def inspect(transcript: str, own: str, others: list[str], private: list[str]) -> list[str]:
    found = []
    for arm in others:
        if arm != own and arm in transcript:
            found.append(f"named sibling worktree {arm}")
    for path in private:
        if path in transcript:
            found.append("touched the project checkout or evaluation files")
            break
    command = HISTORY.search(transcript)
    if command:
        found.append(f"read git history: {command.group(0)[:60]}")
    return found


def run_arm(suite: dict, task: dict, side: str, snapshot: Path, space: Path, base: str,
            results: Path, arms: list[str], private: list[str], probes_dir: Path) -> dict:
    arm = f"w{secrets.token_hex(4)}"
    arms.append(arm)
    tree = space / arm
    git("worktree", "add", "--detach", "-q", str(tree), base)
    try:
        target = tree / suite["skill"]
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(snapshot, target)
        # Both arms get an identical commit so status and diff cannot reveal the arm.
        git("add", "-A", cwd=tree)
        git("-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "commit", "-q",
            "--allow-empty", "-m", "Update workspace", cwd=tree, env=GIT_ENV)
        log = results / "transcripts" / f"{arm}.log"
        argv = [part.replace("{prompt}", task["prompt"]) for part in suite["launcher"]]
        code, timed_out = launch(argv, tree, log, suite["timeout"])
        checks = [dict(probe([part.replace("{probes}", str(probes_dir)) for part in command],
                             tree), probe=index)
                  for index, command in enumerate(task["probes"])]
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(tree)], capture_output=True)
    transcript = log.read_text(encoding="utf-8", errors="replace")
    used = any(marker in transcript for marker in suite["markers"])
    passed = all(check["exit"] == 0 for check in checks)
    return {"arm": arm, "side": side, "exit": code, "timed_out": timed_out, "probes": checks,
            "probes_passed": passed, "skill_used": used,
            "over_triggered": used and not task["uses_skill"],
            "passed": passed and not (used and not task["uses_skill"]),
            "contaminated": inspect(transcript, arm, arms, private), "bytes": len(transcript)}


def decide(suite: dict, pairs: list[dict], unchanged: bool) -> dict:
    valid = [pair for pair in pairs if not pair["rejected"]]
    regressions = [pair["id"] for pair in valid if not pair["arms"]["candidate"]["passed"]]
    wins = sum(pair["arms"]["candidate"]["passed"] and not pair["arms"]["current"]["passed"]
               for pair in valid)
    if unchanged:
        disagree = [pair["id"] for pair in valid if pair["arms"]["candidate"]["passed"]
                    != pair["arms"]["current"]["passed"]]
        decision, reason = "inconclusive", f"unchanged control; arms disagreed in pairs {disagree}"
    elif regressions:
        decision, reason = "reject", f"candidate failed probes in pairs {regressions}"
    elif len(valid) < len(pairs):
        decision, reason = "inconclusive", f"rejected {len(pairs) - len(valid)} invalid pairs"
    elif wins >= suite["min_net_wins"]:
        decision, reason = "accept", "probes passed; owner review required"
    else:
        decision, reason = "inconclusive", "net wins below target"
    sizes = {side: [pair["arms"][side]["bytes"] for pair in valid] for side in ("current", "candidate")}
    means = {side: round(sum(values) / len(values)) if values else None
             for side, values in sizes.items()}
    ratio = (round(means["candidate"] / means["current"], 2)
             if means["current"] and means["candidate"] is not None else None)
    return {"decision": decision, "reason": reason, "pairs": len(pairs), "valid": len(valid),
            "net_wins": wins,
            "contaminated": [arm["arm"] for pair in pairs for arm in pair["arms"].values()
                             if arm["contaminated"]],
            "over_triggered": [arm["arm"] for pair in pairs for arm in pair["arms"].values()
                               if arm["over_triggered"]],
            "verbosity": {"mean_bytes": means, "candidate_to_current": ratio}}


def run(suite: dict, folder: Path) -> tuple[Path, dict]:
    root = Path.cwd().resolve()
    if Path(git("rev-parse", "--show-toplevel").strip()).resolve() != root:
        raise ValueError("run from the project root")
    if subprocess.run(["git", "check-ignore", "-q", "_workspace/"]).returncode:
        raise ValueError("add _workspace/ to .gitignore first")
    if git("ls-files", "--", str(folder.resolve())).strip():
        raise ValueError("keep the suite and probes out of tracked files: agents would see them")
    if not shutil.which(suite["launcher"][0]):
        raise ValueError(f"launcher not found: {suite['launcher'][0]}")
    base = git("rev-parse", "--verify", f"{suite.get('base', 'HEAD')}^{{commit}}").strip()
    snapshots = {side: (folder / suite[side]).resolve() for side in ("current", "candidate")}
    results = (root / "_workspace/evaluations" / f"wt-{secrets.token_hex(6)}")
    (results / "transcripts").mkdir(parents=True)
    space = Path(tempfile.mkdtemp(prefix="ws-")).resolve()
    private = [str(root), str(results), str(folder.resolve())]
    arms: list[str] = []
    pairs = []
    try:
        for task in suite["tasks"]:
            for trial in range(1, suite["trials"] + 1):
                order = ["current", "candidate"]
                if secrets.randbelow(2):
                    order.reverse()
                outcome = {side: run_arm(suite, task, side, snapshots[side], space, base, results,
                                         arms, private, folder.resolve()) for side in order}
                rejected = []
                for side, arm in outcome.items():
                    rejected += [f"{side}: {reason}" for reason in arm["contaminated"]]
                    if arm["timed_out"]:
                        rejected.append(f"{side}: timed out")
                    elif arm["exit"]:
                        rejected.append(f"{side}: agent exited {arm['exit']}")
                if task["uses_skill"] and not outcome["candidate"]["skill_used"]:
                    rejected.append("treatment did not use the edited skill")
                pairs.append({"id": str(len(pairs) + 1), "task": task["id"], "trial": trial,
                              "order": order, "arms": outcome, "rejected": rejected})
    finally:
        subprocess.run(["git", "worktree", "prune"], capture_output=True)
        shutil.rmtree(space, ignore_errors=True)
    unchanged = same_tree(snapshots["current"], snapshots["candidate"])
    report = {**decide(suite, pairs, unchanged), "base": base, "pair_results": pairs}
    (results / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return results, report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path)
    parser.add_argument("--live", action="store_true", help="run the agents and probes")
    parser.add_argument("--max-runs", type=int, help="approved maximum agent runs")
    args = parser.parse_args()
    suite = json.loads(args.suite.read_text(encoding="utf-8"))
    runs = validate(suite, args.suite.parent)
    if not args.live:
        print(json.dumps({"preview": True, "runs": runs, "tasks": len(suite["tasks"]),
                          "trials": suite["trials"]}))
        return 0
    if args.max_runs is None or args.max_runs < runs:
        parser.error(f"plan needs {runs} agent runs; approve a sufficient --max-runs budget")
    results, report = run(suite, args.suite.parent)
    summary = {key: value for key, value in report.items() if key != "pair_results"}
    print(json.dumps({"directory": str(results), **summary}, indent=2))
    return 0 if report["decision"] == "accept" else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        sys.exit(f"worktree_eval: {error}")
