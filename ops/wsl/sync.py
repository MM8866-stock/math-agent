"""Mac user scheduler. One independent job per destination and stream."""

import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import time

BASE = Path.home() / ".local/state/mathagent-wsl-sync"
ROOT = Path(os.environ.get("MATH_SYNC_ROOT", "/Users/mac/Documents/project/MathAgent"))
HERE = Path(__file__).resolve().parent
JOBS = ("wsl-code", "oracle-code")


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False))
    tmp.replace(path)


def tick(job, force=False, plan=False):
    target, kind = job.split("-")
    path = BASE / (job + ".json")
    with (BASE / (target + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if (BASE / "paused").exists() and not plan:
            return
        state = json.loads(path.read_text()) if path.exists() else {}
        now = time.time()
        event = BASE / "commit"
        stamp = event.stat().st_mtime if event.exists() else 0
        triggered = (
            kind == "code" and stamp > state.get("start", 0) and now - stamp >= 60
        )
        if not (force or plan or triggered or now >= state.get("next", 0)):
            return
        script = "standby.py" if job == "oracle-code" else kind + ".py"
        mode = "plan" if plan else "run"
        env = dict(
            os.environ,
            MATH_SYNC_ROOT=str(ROOT),
            MATH_SYNC_TARGET=target,
            PYTHONDONTWRITEBYTECODE="1",
        )
        log = BASE / (job + ".log")
        if log.exists() and log.stat().st_size > 8 * 1024**2:
            log.replace(log.with_suffix(".log.old"))
        with log.open("ab") as output:
            print(dt.datetime.now().isoformat(), job, mode, file=sys.stderr, flush=True)
            result = sp.run(
                [sys.executable, "-B", str(HERE / script), mode],
                cwd=ROOT,
                env=env,
                stdout=output,
                stderr=sp.STDOUT,
            )
        if plan:
            print(job, result.returncode, log)
            return result.returncode
        errors = state.get("errors", 0) + 1 if result.returncode else 0
        delay = (60, 300, 900, 1800)[min(errors - 1, 3)] if errors else 300
        if not errors:
            state["last_success"] = time.time()
        state.update(
            start=now, exit=result.returncode, errors=errors, next=time.time() + delay
        )
        save(path, state)
        if errors == 3:
            sp.run(
                [
                    "osascript",
                    "-e",
                    f'display notification "{job} 同步异常，请查看同步日志" with title "MathAgent"',
                ]
            )

        return result.returncode


def main():
    os.umask(0o077)
    BASE.mkdir(parents=True, exist_ok=True)
    p = argparse.ArgumentParser()
    p.add_argument(
        "action", choices=["status", "pause", "resume", "run", "plan", "tick"]
    )
    p.add_argument("job", choices=JOBS, nargs="?")
    args = p.parse_args()
    paused = BASE / "paused"
    if args.action == "pause":
        paused.touch()
    elif args.action == "resume":
        paused.unlink(missing_ok=True)
    elif args.action == "status":
        print("paused" if paused.exists() else "enabled")
        for job in JOBS:
            file = BASE / (job + ".json")
            print(job, file.read_text() if file.exists() else "pending")
    else:
        codes = []
        for job in [args.job] if args.job else JOBS:
            codes.append(tick(job, args.action == "run", args.action == "plan"))
        return int(any(codes))


if __name__ == "__main__":
    sys.exit(main())
