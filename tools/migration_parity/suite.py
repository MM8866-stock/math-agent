"""固定范围的逐用例恢复、单用例 CLI 调用和保守汇总。"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import environment
from .cli import exit_code
from .evidence import FINGERPRINT_KEYS, _ticket, identifier, open_directory, read_document, validate_fingerprints
from .format import canonical_bytes, load_suite
from .model import ToolError
from .records import load_baseline, validate_bundle, write_report
from .security import safe_projection

ROOT = Path(__file__).resolve().parents[2]
REQUESTS = Path(__file__).parent / "requests"
STATUSES = {"PASS", "PASS_WITH_EXCEPTION", "DIFF", "ERROR", "SKIP", "INCONCLUSIVE"}


def _scope(scope):
    if type(scope) is not dict or not {"scope_id", "targets", "case_ids", "required_capabilities"} <= scope.keys():
        raise ToolError("INVALID_SCOPE")
    identifier(scope["scope_id"])
    for key in ("targets", "case_ids", "required_capabilities"):
        values = scope[key]
        if type(values) is not list or not values or any(type(item) is not str for item in values):
            raise ToolError("INVALID_SCOPE")
        for item in values:
            identifier(item)
        if len(set(values)) != len(values):
            raise ToolError("INVALID_SCOPE")
    if any(target not in ("python", "java") for target in scope["targets"]):
        raise ToolError("INVALID_SCOPE")
    return scope


def expected_pairs(scope):
    """返回 scope 中全部 (target, case_id) 组合的集合。"""
    scope = _scope(scope)
    return {(target, case_id) for target in scope["targets"] for case_id in scope["case_ids"]}


def report_pairs(reports):
    """从报告列表取出 (target, case_id) 集合，并标记是否存在重复。"""
    pairs = []
    for report in reports:
        if type(report) is not dict or type(report.get("target")) is not str or type(report.get("case_id")) is not str:
            raise ToolError("INVALID_REPORT")
        pairs.append((report["target"], report["case_id"]))
    return set(pairs), len(pairs) != len(set(pairs))


def summarize(scope: dict, reports: list[dict]) -> tuple[dict, int]:
    """结构/覆盖错误优先于差异；任何 SKIP、ERROR 或缺目标均不能通过。"""
    expected = expected_pairs(scope)
    actual, duplicate = report_pairs(reports)
    missing, extra = expected - actual, actual - expected
    counts = {status: 0 for status in sorted(STATUSES)}
    coverage = {target: set() for target in scope["targets"]}
    limitations = set(scope.get("limitations", []))
    for report in reports:
        status = report.get("status")
        if status in counts:
            counts[status] += 1
        if (report["target"], report["case_id"]) in expected and status in ("PASS", "PASS_WITH_EXCEPTION", "DIFF"):
            capabilities = report.get("capability_ids", [])
            if type(capabilities) is list and all(type(item) is str for item in capabilities):
                coverage[report["target"]].update(capabilities)
        for limitation in report.get("limitations", []):
            if type(limitation) is str:
                limitations.add(limitation)
    missing_capabilities = {target: sorted(set(scope["required_capabilities"]) - values)
                            for target, values in coverage.items()}
    malformed = any(report.get("status") not in STATUSES or
                    type(report.get("capability_ids")) is not list or
                    any(type(item) is not str for item in report["capability_ids"])
                    for report in reports)
    summary = {"scope": scope["scope_id"], "targets": list(scope["targets"]),
               "counts": counts, "missing": [{"target": target, "case_id": case_id}
                                      for target, case_id in sorted(missing)],
               "extra": [{"target": target, "case_id": case_id} for target, case_id in sorted(extra)],
               "duplicate": duplicate, "missing_capabilities": missing_capabilities,
               "limitations": sorted(limitations), "claims_full_dual": False}
    if duplicate or missing or extra or malformed or any(missing_capabilities.values()):
        return summary, 2
    return summary, exit_code([report["status"] for report in reports])


def run_scope(scope: dict, *, prepare, run) -> tuple[dict, int]:
    """按目标→用例逐 pair 准备；单 pair 异常不吞掉后续报告。"""
    expected_pairs(scope)
    reports = []
    for target in scope["targets"]:
        for case_id in scope["case_ids"]:
            try:
                ticket = prepare(target, case_id)
                report = run(target, case_id, ticket)
                if type(report) is not dict:
                    raise ToolError("INVALID_REPORT")
            except Exception:
                report = {"target": target, "case_id": case_id, "status": "ERROR", "capability_ids": []}
            reports.append(report)
    return summarize(scope, reports)


def _targets(scope, mode, state):
    """双目标只允许在 compare 且 Java 目标身份预检通过时使用；record/selfcheck 只准单目标。"""
    targets = scope["targets"]
    if targets == ["python"]:
        return targets
    if mode != "compare" or targets != ["python", "java"] or state.get("target") != "java":
        raise ToolError("TARGET_NOT_AVAILABLE")
    from .java_environment import preflight
    preflight(state)
    return targets


def _safe_error(code, target, case_id):
    return {"target": target, "case_id": case_id, "status": "ERROR", "capability_ids": [],
            "issues": [{"code": code, "path": "$"}], "limitations": [], "claims_full_dual": False}


def _mkdir(path):
    with open_directory(path.parent) as parent:
        try:
            os.mkdir(path.name, 0o700, dir_fd=parent)
        except FileExistsError:
            raise ToolError("OUTPUT_EXISTS") from None
        except OSError:
            raise ToolError("OUTPUT_WRITE_FAILED") from None


def _child_env(*, secret=None):
    # 绝不继承宿主 .env、代理、Python 路径或 runtime.env 的数据库凭据。
    keys = ("PATH", "HOME", "DOCKER_HOST", "PI_SCRATCH_DIR")
    result = {key: os.environ[key] for key in keys if key in os.environ}
    result["PYTHONDONTWRITEBYTECODE"] = "1"
    if secret is not None:
        result["PARITY_JWT_SECRET"] = secret
    return result


def _jwt_secret(runtime):
    """只从私有 runtime.env 读取单个明示键，不执行或注入其余行。"""
    from .environment import _env_digest
    from .evidence import _read_at

    _env_digest(runtime / "runtime.env")
    with open_directory(runtime) as parent:
        raw = _read_at(parent, "runtime.env")
    try:
        lines = raw.decode("ascii").splitlines()
    except UnicodeError:
        raise ToolError("INVALID_ENV_FILE") from None
    values = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if not sep or key in values:
            raise ToolError("INVALID_ENV_FILE")
        values[key] = value
    secret = values.get("PARITY_JWT_SECRET")
    if not secret or len(secret.encode("utf-8")) < 32:
        raise ToolError("INVALID_ENV_FILE")
    return secret


def _core_report(report, ticket, target, case_id, capabilities, secret, mode=None):
    """只有经核心格式与本次票据绑定验证的报告才可作为成功/差异。"""
    if type(report) is not dict or report.get("target") != target or report.get("case_id") != case_id:
        raise ToolError("INVALID_REPORT")
    if (report.get("status") not in STATUSES or report.get("claims_full_dual") is not False
            or report.get("scope") != "single-case" or report.get("mode") not in ("record", "selfcheck", "compare")
            or (mode is not None and report["mode"] != mode)
            or type(report.get("issues")) is not list or type(report.get("issue_count")) is not int
            or report["issue_count"] < len(report["issues"])
            or type(report.get("capability_ids")) is not list
            or report["capability_ids"] != capabilities):
        raise ToolError("INVALID_REPORT")
    env = report.get("environment")
    if type(env) is not dict or not {"build", "roles", "prepare_id"} <= env.keys():
        raise ToolError("INVALID_REPORT")
    _ticket(env)
    if env != read_document(ticket) or env["target"] != target or env["case_id"] != case_id:
        raise ToolError("INVALID_REPORT")
    fingerprints = report.get("fingerprints")
    validate_fingerprints(fingerprints)
    if fingerprints != {key: env[key] for key in FINGERPRINT_KEYS}:
        raise ToolError("INVALID_REPORT")
    projected, leaks = safe_projection(report, {secret})
    if leaks:
        raise ToolError("SECRET_EXPOSURE")
    canonical_bytes(projected)
    return projected


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        """参数错误统一抛 INVALID_ARGUMENTS，不打印用法文本。"""
        raise ToolError("INVALID_ARGUMENTS")


def _parser():
    parser = _Parser(description="固定范围 HTTP 契约编排", allow_abbrev=False)
    commands = parser.add_subparsers(dest="mode", required=True, parser_class=_Parser)
    for name in ("record", "selfcheck", "compare"):
        sub = commands.add_parser(name, allow_abbrev=False)
        sub.add_argument("--runtime", type=Path, required=True)
        sub.add_argument("--scope", required=True)
        sub.add_argument("--out", type=Path, required=True)
        if name != "record":
            sub.add_argument("--baseline", type=Path, required=True)
    return parser


def _execute(args):
    identifier(args.scope)
    scopes = read_document(REQUESTS / "scopes.json")
    if type(scopes) is not dict or args.scope not in scopes:
        raise ToolError("SCOPE_NOT_FOUND")
    scope = _scope(scopes[args.scope])
    if scope["scope_id"] != args.scope or type(scope.get("suite")) is not str:
        raise ToolError("INVALID_SCOPE")
    identifier(Path(scope["suite"]).stem)
    if scope["suite"] != Path(scope["suite"]).stem + ".json":
        raise ToolError("INVALID_SCOPE")
    cases_file = REQUESTS / scope["suite"]
    suite = load_suite(canonical_bytes(read_document(cases_file)))
    cases = {case["case_id"]: case for case in suite["cases"]}
    if any(case_id not in cases for case_id in scope["case_ids"]):
        raise ToolError("CASE_NOT_FOUND")
    runtime = environment._runtime(args.runtime)
    state = environment._state(runtime)
    # 整个范围先做静态可用性检查，不能用 Python 票据假扮 Java。
    _targets(scope, args.mode, state)
    if not state["image_id"]:
        raise ToolError("IMAGE_NOT_BUILT")
    secret = _jwt_secret(runtime)
    out = args.out.absolute()
    scratch = Path(os.environ.get("PI_SCRATCH_DIR", "")).absolute()
    if (not os.environ.get("PI_SCRATCH_DIR") or ".." in out.parts or out == scratch
            or scratch not in out.parents or any(part.lower() == "approved" for part in out.parts)):
        raise ToolError("UNSAFE_OUTPUT")
    if args.mode != "record":
        with open_directory(args.baseline):
            pass
        # 在 prepare 前确认所有基线可用，避免不必要的资源重置；双端 compare 共用同一份
        # 人工批准的 Python 基线，selfcheck 只读本侧 Python 候选。
        for case_id in scope["case_ids"]:
            baseline = load_baseline(args.baseline, case_id, approved_only=args.mode == "compare")
            if baseline["source_target"] != "python":
                raise ToolError("SELFCHECK_TARGET_MISMATCH" if args.mode == "selfcheck"
                                else "BASELINE_TARGET_MISMATCH")
    _mkdir(out)
    for name in ("runs", "reports", "candidates") if args.mode == "record" else ("runs", "reports"):
        _mkdir(out / name)
    reports, seen_ids = [], set()
    for target in scope["targets"]:
        _mkdir(out / "runs" / target)
        _mkdir(out / "reports" / target)
        for case_id in scope["case_ids"]:
            run_dir = out / "runs" / target / case_id
            _mkdir(run_dir)
            report = None
            try:
                prepared = subprocess.run([sys.executable, "-S", "-m", "tools.migration_parity.environment",
                                           "prepare-case", "--runtime", str(runtime), "--target", target,
                                           "--cases", str(cases_file), "--case-id", case_id], cwd=ROOT,
                                          env=_child_env(), capture_output=True, timeout=900, check=False)
                if prepared.returncode or len(prepared.stdout) > 4096:
                    raise ToolError("PREPARE_FAILED")
                from .format import loads_strict
                response = loads_strict(prepared.stdout)
                if type(response) is not dict or type(response.get("ticket")) is not str:
                    raise ToolError("PREPARE_FAILED")
                ticket = Path(response["ticket"])
                if ticket.parent != runtime or ticket.name != response.get("prepare_id", "") + "-environment.json":
                    raise ToolError("PREPARE_FAILED")
                ident = response["prepare_id"]
                identifier(ident)
                if ident in seen_ids:
                    raise ToolError("PREPARE_ID_REUSED")
                seen_ids.add(ident)
                cmd = [sys.executable, "-S", "-m", "tools.migration_parity.parity", args.mode,
                       "--target", target, "--case-id", case_id, "--cases", str(cases_file),
                       "--environment", str(ticket), "--report", str(run_dir / "core-report.json")]
                if args.mode == "record":
                    cmd += ["--out", str(run_dir / "candidate")]
                else:
                    cmd += ["--baseline", str(args.baseline)]
                result = subprocess.run(cmd, cwd=ROOT, env=_child_env(secret=secret),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        timeout=180, check=False)
                report = _core_report(read_document(run_dir / "core-report.json"), ticket, target,
                                      case_id, cases[case_id]["capability_ids"], secret, args.mode)
                if result.returncode != exit_code([report["status"]]):
                    raise ToolError("CORE_EXIT_MISMATCH")
                if args.mode == "record" and report["status"] in ("PASS", "PASS_WITH_EXCEPTION"):
                    bundle = load_baseline(run_dir / "candidate", case_id, approved_only=False)
                    validate_bundle(bundle)
                    if bundle["source_target"] != target or bundle["fingerprints"] != report["fingerprints"]:
                        raise ToolError("INVALID_BUNDLE")
                    destination = out / "candidates"
                    write_report(destination / (case_id + ".json"), bundle, {secret})
            except (ToolError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
                code = error.code if isinstance(error, ToolError) else "SUITE_EXECUTION_FAILED"
                report = _safe_error(code, target, case_id)
            write_report(out / "reports" / target / (case_id + ".json"), report, {secret})
            reports.append(report)
    summary, code = summarize(scope, reports)
    write_report(out / "summary.json", summary, {secret})
    sys.stdout.write(canonical_bytes(summary).decode("utf-8") + "\n")
    return code


def main(argv: list[str] | None = None) -> int:
    """校验 Python 版本后解析参数并执行套件，失败只输出稳定错误码并返回 2。"""
    if sys.version_info < (3, 11):
        sys.stderr.write('{"error":{"code":"PYTHON_VERSION_UNSUPPORTED"}}\n')
        return 2
    try:
        args = _parser().parse_args(argv)
        return _execute(args)
    except (ToolError, OSError, ValueError, KeyError, TypeError) as error:
        code = error.code if isinstance(error, ToolError) else "SUITE_EXECUTION_FAILED"
        sys.stderr.write(canonical_bytes({"error": {"code": code}}).decode("utf-8") + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
