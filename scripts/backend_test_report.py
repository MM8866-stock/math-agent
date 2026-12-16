"""归档后端 L3 报告。直接运行时，导入 Phoenix 分片结果并重建本机索引。"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
REPORTS = REPO / ".runtime" / "reports"
BEIJING = timezone(timedelta(hours=8))
PHOENIX = re.compile(r"phoenix-backend-([0-9a-f]{7,40})-\d{8}(?:-[\w.-]+)?")
LABELS = {"passed": "通过", "failed": "失败", "incomplete": "未完整执行"}


def write_atomic(path: Path, text: str) -> None:
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, encoding="utf-8", delete=False
    ) as tmp:
        tmp.write(text)
    os.replace(tmp.name, path)


def write_json(path: Path, data: dict) -> None:
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("报告应为 JSON 对象")
    return data


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=REPO, text=True).strip()


def timestamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, BEIJING).isoformat(timespec="milliseconds")


def start(root: Path, ci_dir: Path | None) -> Path:
    if ci_dir:
        run = ci_dir
        run.mkdir(parents=True, exist_ok=False)
    else:
        root.mkdir(parents=True, exist_ok=True)
        run = Path(tempfile.mkdtemp(prefix="backend-l3-", dir=root))
    write_json(
        run / "run.json",
        {
            "source": "ci" if ci_dir else "local",
            "commit": git("rev-parse", "HEAD"),
            "dirty": bool(git("status", "--porcelain")),
            "start": time.time(),
        },
    )
    return run


def summarize(run: Path, metadata: dict, verify: dict | None) -> dict:
    start_at, end_at = metadata["start"], metadata["end"]
    if end_at < start_at:
        raise ValueError(f"{run} 结束时间早于开始时间")
    result = verify or {}
    collected = result.get("collected_count")
    executed = result.get("executed_count")
    complete = bool(result.get("ok") is True and collected and collected == executed)
    passed = skipped = failures = rate = None
    if verify is not None:
        outcomes = verify["outcomes"]
        passed, skipped = outcomes["passed"], outcomes["skipped"]
        # 调用失败和清理错误可能对应同一用例，按实际用例计数。
        failures = executed - passed - skipped
        if min(passed, skipped, failures) < 0:
            raise ValueError(f"{run} 用例统计不一致")
        if executed > skipped:
            rate = round(100 * passed / (executed - skipped), 2)
    status = "incomplete"
    if complete:
        status = "failed" if failures or metadata["exit_code"] else "passed"
    return {
        "directory": run.name,
        "source": metadata["source"],
        "commit": metadata["commit"],
        "dirty": metadata.get("dirty"),
        "started_at": timestamp(start_at),
        "finished_at": timestamp(end_at),
        "elapsed_seconds": round(end_at - start_at, 3),
        "timing": metadata["timing"],
        "exit_code": metadata["exit_code"],
        "status": status,
        "complete": complete,
        "collected": collected,
        "executed": executed,
        "passed": passed,
        "skipped": skipped,
        "failed_or_error": failures,
        "pass_rate_percent": rate,
        "outcomes": result.get("outcomes"),
    }


def row(summary: dict, *, link: bool) -> str:
    commit = summary["commit"][:8] + ("*" if summary["dirty"] else "")
    directory = summary["directory"]
    if link:
        commit = f"[{commit}](../{directory}/summary.md)"
    minutes, seconds = divmod(round(summary["elapsed_seconds"]), 60)
    rate = summary["pass_rate_percent"]
    fields = [
        summary["finished_at"][:19].replace("T", " "),
        summary["source"],
        commit,
        LABELS[summary["status"]],
        f"{minutes}:{seconds:02}",
        summary["collected"],
        summary["executed"],
        summary["passed"],
        summary["failed_or_error"],
        summary["skipped"],
        f"{rate:.2f}%" if rate is not None else None,
    ]
    return (
        "| "
        + " | ".join("—" if value is None else str(value) for value in fields)
        + " |"
    )


TABLE = (
    "| 结束时间（北京） | 环境 | 提交 | 结果 | 分:秒 | 收集 | 执行 | 通过 | 失败或错误 | 跳过 | 通过率 |\n"
    "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
)
NOTE = "通过率按已执行用例扣除跳过项计算。星号表示运行开始时工作区有未提交改动。"


def save_summary(run: Path, summary: dict) -> None:
    text = [
        "# 后端全量测试",
        "",
        TABLE,
        row(summary, link=False),
        "",
        NOTE,
        "",
        f"时间范围为 {summary['started_at']} 至 {summary['finished_at']}。{summary['timing']}",
        "",
        f"提交 `{summary['commit']}`，报告目录 `{run.name}`。",
    ]
    if summary["outcomes"]:
        outcomes = summary["outcomes"]
        text.extend(
            [
                "",
                f"断言或调用失败 {outcomes['failed']}，准备错误 {outcomes['setup_errors']}，"
                f"清理错误 {outcomes['teardown_errors']}，其他错误 {outcomes['other_errors']}。",
            ]
        )
    if not summary["complete"]:
        text.extend(
            ["", "完整性校验未通过或缺少执行证据，请核对本次测试日志和收集清单。"]
        )
        if summary.get("missing_reports"):
            text.append(
                "缺少的分层报告为 " + "、".join(summary["missing_reports"]) + "。"
            )
    if summary["exit_code"]:
        text.extend(["", f"执行流程退出码为 {summary['exit_code']}。"])
    write_atomic(run / "summary.md", "\n".join(text) + "\n")
    write_json(run / "summary.json", summary)


def phoenix_summary(run: Path, commit: str) -> dict:
    timing = dict(
        line.split("=", 1)
        for line in (run / "wall-timing.txt").read_text().splitlines()
        if line
    )
    start_at, end_at = int(timing["WALL_START"]), int(timing["WALL_END"])
    if end_at - start_at != int(timing["WALL_ELAPSED"]):
        raise ValueError(f"{run} 分片总计时不一致")
    codes = [int(code) for code in timing["RCS"].split(",")]
    return summarize(
        run,
        {
            "source": "phoenix-node",
            "commit": commit,
            "start": start_at,
            "end": end_at,
            "timing": "按 wall-timing.txt 的整轮并行耗时统计。",
            "exit_code": next((code for code in codes if code), 0),
        },
        read_json(run / "verify.json"),
    )


def refresh(root: Path) -> dict:
    index = root / "backend-tests"
    index.mkdir(parents=True, exist_ok=True)
    with (index / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        history = []
        pending = []
        for run in root.iterdir():
            match = PHOENIX.fullmatch(run.name)
            if not run.is_dir() or (
                not match and not run.name.startswith("backend-l3-")
            ):
                continue
            try:
                if match and (run / "wall-timing.txt").is_file():
                    summary = phoenix_summary(run, match[1])
                    save_summary(run, summary)
                else:
                    summary = read_json(run / "summary.json")
                    summary["directory"] = run.name
                    if not isinstance(summary["complete"], bool) or summary[
                        "complete"
                    ] != (summary["status"] != "incomplete"):
                        raise ValueError("无效的完整性或执行状态")
                    started = datetime.fromisoformat(summary["started_at"])
                    finished = datetime.fromisoformat(summary["finished_at"])
                    if (
                        started.tzinfo is None
                        or finished.tzinfo is None
                        or finished < started
                    ):
                        raise ValueError("报告起止时间无效")
                    summary.update(
                        started_at=timestamp(started.timestamp()),
                        finished_at=timestamp(finished.timestamp()),
                    )
                    if not (run / "summary.md").is_file():
                        save_summary(run, summary)
                    else:
                        row(summary, link=True)
                history.append(summary)
            except (
                ValueError,
                KeyError,
                TypeError,
                OverflowError,
                FileNotFoundError,
            ) as exc:
                pending.append(run.name)
                print(f"报告尚未生成或无法核对 {run} ({exc})", file=sys.stderr)
        history.sort(
            key=lambda s: (s["finished_at"], s["started_at"], s["directory"]),
            reverse=True,
        )
        latest = history[0] if history else None
        complete = next((s for s in history if s["complete"]), None)
        text = ["# 后端全量测试记录", ""]
        if pending:
            text.extend(
                [
                    "下列目录尚未计入，最新结果待核对。",
                    "",
                    *(f"- `{name}`" for name in sorted(pending)),
                    "",
                ]
            )
        for title, item in [("最近一次", latest), ("最近一次完整执行", complete)]:
            if title == "最近一次完整执行" and latest is complete:
                continue
            if item:
                text.append(
                    f"{title}为 [{item['source']} · {item['commit'][:8]} · {LABELS[item['status']]}]"
                    f"(../{item['directory']}/summary.md)。\n"
                )
            else:
                text.append(f"{title}暂无记录。\n")
        text.extend(
            [
                TABLE,
                *(row(s, link=True) for s in history),
                "",
                NOTE,
                "按实际结束时间倒序排列，各环境的计时范围见单次摘要。",
            ]
        )
        data = {
            "latest": latest,
            "latest_complete": complete,
            "history": history,
            "pending": sorted(pending),
        }
        write_atomic(index / "latest.md", "\n".join(text) + "\n")
        write_json(index / "latest.json", data)
        return data


def finish(run: Path, exit_code: int) -> int:
    metadata = read_json(run / "run.json")
    if "end" not in metadata:
        metadata.update(
            end=time.time(),
            exit_code=exit_code,
            timing="从开始收集到执行流程结束，包含中间步骤。",
        )
        write_json(run / "run.json", metadata)
    collection = run / "collection.json"
    xml = sorted(run.glob("*.xml"))
    verification = None
    if collection.exists() and xml:
        output = run / "verify.json"
        output.unlink(missing_ok=True)
        check = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tests.shard_plan",
                "--verify",
                "--collection",
                str(collection),
                "--junit",
                *map(str, xml),
                "--out",
                str(output),
            ],
            cwd=REPO / "backend",
            stdout=subprocess.DEVNULL,
            check=False,
        )
        if output.exists() and check.returncode in (0, 1):
            verification = read_json(output)
            if check.returncode:
                verification["ok"] = False
    summary = summarize(run, metadata, verification)
    if metadata["source"] == "ci":
        plan_summary_path = run / "plan_summary.json"
        if plan_summary_path.is_file():
            plan_meta = read_json(plan_summary_path)
            groups_count = plan_meta.get("groups_count")
            if not isinstance(groups_count, int) or isinstance(groups_count, bool) or groups_count < 1:
                raise ValueError(f"{plan_summary_path} 中的 groups_count 无效")
            expected = {f"shard-{idx}.xml" for idx in range(groups_count)}
        else:
            expected = {"unit.xml", "offline_e2e.xml", "migration.xml", "db.xml"}
        missing = sorted(expected.difference(path.name for path in xml))
        if missing:
            summary.update(complete=False, status="incomplete", missing_reports=missing)
    save_summary(run, summary)
    markdown = (run / "summary.md").read_text()
    print(markdown)
    if metadata["source"] == "ci":
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open(
            "a", encoding="utf-8"
        ) as stream:
            stream.write(markdown)
    else:
        refresh(run.parent)
    return metadata["exit_code"] or int(summary["status"] != "passed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPORTS)
    actions = parser.add_subparsers(dest="action")
    begin = actions.add_parser("start")
    begin.add_argument("--ci-dir", type=Path)
    end = actions.add_parser("finish")
    end.add_argument("run", type=Path)
    end.add_argument("--exit-code", type=int, required=True)
    args = parser.parse_args()
    if args.action == "start":
        print(start(args.root.resolve(), args.ci_dir))
    elif args.action == "finish":
        return finish(args.run.resolve(), args.exit_code)
    else:
        index = refresh(args.root)
        print((args.root / "backend-tests/latest.md").read_text())
        if not index["latest"]:
            return 1
        head = git("rev-parse", "HEAD")
        dirty = bool(git("status", "--porcelain"))
        print("当前工作树", head[:8], "有未提交改动" if dirty else "干净")
        latest = index["latest"]
        if dirty or latest["dirty"] or not head.startswith(latest["commit"]):
            print("当前代码与最近一次测试快照可能有差异，引用结果时请注明测试提交。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
