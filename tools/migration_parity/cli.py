"""单用例契约 CLI；help 无副作用，所有输出先安全投影。"""
import argparse
import hashlib
import os
import sys
import time
from pathlib import Path

from .evidence import (FINGERPRINT_KEYS, claim_environment, finish_environment, identifier, inspect_environment,
                       open_directory, read_document, validate_fingerprints)
from .format import canonical_bytes, load_suite, loads_strict
from .model import Issue, Limits, ToolError
from .records import compare_bundle, load_baseline, save_candidate, write_report
from .security import issue_token, safe_projection
from .transport import send


class _SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        """把参数解析错误统一转成不带原文的 INVALID_ARGUMENTS 工具错误。"""
        raise ToolError("INVALID_ARGUMENTS")


def _parser() -> argparse.ArgumentParser:
    parser = _SafeParser(prog="parity.py", allow_abbrev=False, description="Java/Python 单用例 HTTP 契约工具")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, description in (("record", "录制候选，不自动批准"), ("compare", "比较人工批准基线"),
                              ("selfcheck", "同侧重复性检查，可读取候选")):
        command = commands.add_parser(name, help=description, description=description, allow_abbrev=False)
        command.add_argument("--target", required=True, choices=("python", "java"))
        command.add_argument("--case-id", required=True)
        command.add_argument("--cases", required=True, type=Path)
        command.add_argument("--environment", required=True, type=Path)
        command.add_argument("--report", type=Path, help="新报告文件，父目录须存在；不覆盖")
        command.add_argument("--fixture-root", type=Path, default=Path(__file__).parent / "fixtures")
        if name == "record":
            command.add_argument("--out", required=True, type=Path, help="尚不存在的候选目录")
        else:
            command.add_argument("--baseline", required=True, type=Path)
    return parser


def _write_error(code: str) -> int:
    projected, _ = safe_projection({"error": {"code": code}}, set())
    sys.stderr.write(canonical_bytes(projected).decode("utf-8") + "\n")
    return 2


def exit_code(statuses: list[str]) -> int:
    """把状态列表折算为退出码：空/非法或含 ERROR、SKIP、INCONCLUSIVE 返回 2，含 DIFF 返回 1，否则 0。"""
    allowed = {"PASS", "PASS_WITH_EXCEPTION", "DIFF", "ERROR", "SKIP", "INCONCLUSIVE"}
    if not statuses or any(status not in allowed for status in statuses):
        return 2
    if any(status in {"ERROR", "SKIP", "INCONCLUSIVE"} for status in statuses):
        return 2
    return 1 if "DIFF" in statuses else 0


def _unused_output(path: Path) -> None:
    if any(part.lower() == "approved" for part in path.absolute().parts):
        raise ToolError("APPROVED_OUTPUT_FORBIDDEN")
    with open_directory(path.parent) as parent:
        try:
            os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise ToolError("OUTPUT_EXISTS")


def _scan_response(response, secrets: set[str]) -> None:
    # 在 bytes/status_only、alias 及中间轮询丢弃原文之前检查，不改变业务响应。
    media_type = next((value for name, value in response.headers.items()
                       if name.lower() == "content-type"), "").split(";", 1)[0].strip().lower()
    try:
        body = loads_strict(response.body)
    except ToolError:
        if media_type == "application/json" or media_type.endswith("+json"):
            raise ToolError("JSON_SCAN_FAILED") from None
        try:
            body = response.body.decode("utf-8", errors="strict")
        except UnicodeError:
            body = response.body
    _, issues = safe_projection({"headers": response.headers, "body": body}, secrets)
    if issues:
        raise ToolError("SECRET_EXPOSURE")


def _record_progress(report: dict, result: dict) -> None:
    report.update(issues=result["issues"], observations=result["observations"],
                  completed_steps=len(result["responses"]),
                  rule_hits=[{"step_id": item["step_id"], "rule_hits": item["snapshot"].get("rule_hits", {})}
                             for item in result["responses"]])


def _run(args, report: dict, secrets: set[str], claimed: list[bool]) -> dict | None:
    from .workflow import WorkflowError, execute_case

    identifier(args.case_id)
    suite = load_suite(canonical_bytes(read_document(args.cases)))
    case = next((item for item in suite["cases"] if item["case_id"] == args.case_id), None)
    if case is None:
        raise ToolError("CASE_NOT_FOUND")
    report["case_id"] = case["case_id"]
    if args.report:
        _unused_output(args.report)
    if args.command == "record":
        _unused_output(args.out)
        baseline = None
    else:
        baseline = load_baseline(args.baseline, args.case_id, approved_only=args.command == "compare")
        if args.command == "selfcheck" and baseline["source_target"] != args.target:
            raise ToolError("SELFCHECK_TARGET_MISMATCH")
    ticket, evidence = inspect_environment(args.environment)
    if type(evidence) is not dict or not {"schema_heads", "fixture_sha256"} <= evidence.keys():
        raise ToolError("INVALID_READBACK_EVIDENCE")
    expected = {key: suite[key] for key in ("contract_revision", "fixture_set", "dependency_profile")}
    expected.update(schema_heads=evidence["schema_heads"], fixture_sha256=evidence["fixture_sha256"],
                    case_sha256=hashlib.sha256(canonical_bytes(case)).hexdigest())
    validate_fingerprints(expected)
    rules = [{"step_id": step["step_id"], "compare": step["compare"]} for step in case["steps"]]
    if baseline is not None:
        for field, value in (("fingerprints", expected), ("applied_rules", rules), ("limitations", case["limitations"])):
            if canonical_bytes(baseline[field]) != canonical_bytes(value):
                raise ToolError("BUNDLE_CONTRACT_MISMATCH")
    # 环境预检不可代替 claim；消费时重新读取，并以其返回 origin/roles 为准。
    ticket = claim_environment(args.environment, target=args.target, case_id=args.case_id,
                               expected=expected, now=int(time.time()))
    claimed[0] = True
    report.update(environment=ticket, fingerprints={key: ticket[key] for key in FINGERPRINT_KEYS},
                  capability_ids=case["capability_ids"], coverage_class=case["coverage_class"],
                  limitations=case["limitations"], applied_rules=rules)
    secret = b""
    if any(step["request"]["identity"] != "none" for step in case["steps"]):
        text = os.environ.get("PARITY_JWT_SECRET")
        if not text:
            raise ToolError("JWT_SECRET_REQUIRED")
        secrets.add(text)
        secret = text.encode("utf-8")
    # 基线/元数据也要扫描；请求 token 在每次签发时继续登记。
    if safe_projection({"environment": ticket, "baseline": baseline}, secrets)[1]:
        raise ToolError("SECRET_EXPOSURE")

    def send_request(request):
        value = dict(request)
        remaining = value.pop("_remaining_s", 10.0)
        token = None if value["identity"] == "none" else issue_token(value["identity"], secret, int(time.time()))
        headers = {}
        if token is not None:
            secrets.add(token)
            headers["Authorization"] = "Bearer " + token
        response = send(ticket["origin"], value, headers=headers, fixture_root=args.fixture_root,
                        limits=Limits(timeout_s=min(10.0, remaining)))
        _scan_response(response, secrets)
        return response

    try:
        result = execute_case(case, send_request, monotonic=time.monotonic, sleep=time.sleep)
    except WorkflowError as error:
        _record_progress(report, error.result)
        raise
    _record_progress(report, result)
    bundle = {"format_version": 1, "case_id": args.case_id, "source_target": args.target,
              "state": "candidate", "approval": None, "fingerprints": expected,
              "responses": result["responses"], "applied_rules": rules, "limitations": case["limitations"]}
    if not report["issues"]:
        report["issues"].extend(compare_bundle(baseline or bundle, bundle, args.target))
    if report["issues"]:
        report["status"] = "DIFF"
        return None
    has_exceptions = any(entry["compare"].get(group) for entry in rules
                         for group in ("ignore_paths", "allow_extra_paths", "time_paths", "numeric_tolerances"))
    report["status"] = "PASS_WITH_EXCEPTION" if has_exceptions else "PASS"
    return bundle if args.command == "record" else None


def _finish(args, report: dict, bundle: dict | None, secrets: set[str]) -> int:
    projected, leaks = safe_projection(report, secrets)
    if leaks:
        projected["status"] = "DIFF" if projected["status"] != "ERROR" else "ERROR"
        projected["issues"].extend(safe_projection(leaks, secrets)[0])
        bundle = None
    projected["issue_count"] = len(projected["issues"])
    projected["truncated"] = len(projected["issues"]) > 100
    projected["issues"] = projected["issues"][:100]
    # 报告可编码/可安全输出后才发布候选，避免无报告的敏感成功候选。
    canonical_bytes(projected)
    if bundle is not None:
        save_candidate(args.out, bundle, secrets)
    if args.report:
        write_report(args.report, projected, secrets)
    sys.stdout.write(canonical_bytes(projected).decode("utf-8") + "\n")
    return exit_code([projected["status"]])

def main(argv: list[str] | None = None) -> int:
    """解析参数、执行用例并汇总安全投影后的报告，返回进程退出码。"""
    try:
        args = _parser().parse_args(argv)
    except ToolError as error:
        return _write_error(error.code)
    except Exception:
        return _write_error("INTERNAL_TOOL_ERROR")
    report = {"mode": args.command, "target": args.target, "case_id": None,
              "scope": "single-case", "claims_full_dual": False, "status": "ERROR",
              "issues": [], "observations": [], "completed_steps": 0}
    secrets: set[str] = set()
    bundle = None
    claimed = [False]
    try:
        configured_secret = os.environ.get("PARITY_JWT_SECRET")
        if configured_secret:
            secrets.add(configured_secret)
        bundle = _run(args, report, secrets, claimed)
    except ToolError as error:
        report["status"] = "DIFF" if error.code == "SECRET_EXPOSURE" else "ERROR"
        report["issues"].append(Issue(error.code, "$"))
    except Exception:
        report["status"] = "ERROR"
        report["issues"].append(Issue("INTERNAL_TOOL_ERROR", "$"))
    if claimed[0]:
        try:
            finish_environment(args.environment)
        except ToolError as error:
            report["status"] = "ERROR"
            report["issues"].append(Issue(error.code, "$"))
            bundle = None
        except Exception:
            report["status"] = "ERROR"
            report["issues"].append(Issue("INTERNAL_TOOL_ERROR", "$"))
            bundle = None
    try:
        return _finish(args, report, bundle, secrets)
    except ToolError as error:
        return _write_error(error.code)
    except Exception:
        return _write_error("INTERNAL_TOOL_ERROR")
