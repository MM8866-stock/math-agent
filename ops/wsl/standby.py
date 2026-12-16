"""Deploy committed application changes to the existing Phoenix compose project."""

import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess as sp
import sys

spec = importlib.util.spec_from_file_location(
    "sync_source", Path(__file__).with_name("code.py")
)
source = importlib.util.module_from_spec(spec)
spec.loader.exec_module(source)
STATE = Path.home() / ".local/state/mathagent-wsl-sync/release/live.json"
PATHS = [
    ".dockerignore",
    "backend",
    "frontend",
    "scripts/zjw",
    ":(exclude,glob)**/.env*",
    ":(exclude)backend/tests",
    ":(exclude)frontend/tests",
    ":(exclude)frontend/playwright.config.ts",
    ":(exclude)backend/storage",
    ":(exclude,glob)**/.npmrc",
]
SSH = source.SSH + ["phoenix-node"]
CHECK = """set -eu
cd ~/mathagent-migration/deployment
for svc in api web worker beat; do
 sudo -n docker inspect -f '{{.Config.Image}} {{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' mathagent-node-$svc-1
done"""


def check(live):
    return "\n".join(
        f"mathagent-release-{kind}:{live} healthy"
        for kind in ("backend", "frontend", "backend")
    ) + f"\nmathagent-release-backend:{live} running"


def changed(old, new):
    return set(
        sp.check_output(
            [
                "git",
                "diff",
                "--name-only",
                "--no-renames",
                "-z",
                old,
                new,
                "--",
                *PATHS,
            ],
            cwd=source.ROOT,
        ).split(b"\0")
    ) - {b""}


def main():
    source.repo()
    source.idle_git()
    head = source.head()
    state = json.loads(STATE.read_text())
    base, live = state["base"], state["live"]
    source.git("merge-base", "--is-ancestor", base, head)
    current = sp.check_output(SSH + [CHECK], timeout=90).decode().strip()
    source.require(current == check(live), "Phoenix changed or unhealthy")
    updates = changed(base, head)
    if not updates or not changed(live, head):
        print(json.dumps(dict(status="current", live=live, main=head)))
        return
    # A partial main must not remove files deployed from the initial working tree.
    for name in changed(base, live) & changed(live, head):
        source.require(name in updates, "pending snapshot files")
    source.scan(base, head)
    if sys.argv[1] == "plan":
        print(json.dumps(dict(status="pending", live=live, main=head)))
        return
    archive = sp.check_output(
        ["git", "archive", "--format=tar.gz", head, "--", *PATHS], cwd=source.ROOT
    )
    digest = hashlib.sha256(archive).hexdigest()
    command = f'''set -eu
umask 077
cd ~/mathagent-migration/deployment
exec 9>production.lock
flock -w 600 9
test "$({CHECK})" = '{check(live)}'
f=$(mktemp "$PWD/mac-release/context.XXXXXXXX")
trap 'unlink "$f"' EXIT
cat >"$f"
echo "{digest}  $f" | sha256sum -c -
python3 -c 'import receive,sys,pathlib; receive.validate(pathlib.Path(sys.argv[1]),"{head}")' "$f"
bash deploy.sh {head} "$f"'''
    sp.run(SSH + [command], input=archive, timeout=3600, check=True)
    source.require(
        sp.check_output(SSH + [CHECK], timeout=90).decode().strip() == check(head),
        "release not healthy",
    )
    source.save(STATE, dict(base=head, live=head))


if __name__ == "__main__":
    main()
