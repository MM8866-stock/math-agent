"""候选、人工批准基线与步骤比较；绝不自动批准或覆盖既有文件。"""
import os
import uuid
from pathlib import Path

from .compare import _timestamp, _validate_config, _validate_snapshot, compare_snapshot
from .evidence import identifier, open_directory, read_document, validate_fingerprints
from .format import canonical_bytes
from .model import Issue, ToolError
from .security import safe_projection

_BUNDLE_KEYS = {"format_version", "case_id", "source_target", "state", "approval", "fingerprints",
                "responses", "applied_rules", "limitations"}


def validate_bundle(bundle: object) -> dict:
    """校验候选/批准 bundle 的字段闭包、身份、指纹、批准信息与步骤规则，返回原对象。"""
    canonical_bytes(bundle)
    if type(bundle) is not dict or bundle.keys() != _BUNDLE_KEYS:
        raise ToolError("INVALID_BUNDLE")
    if type(bundle["format_version"]) is not int or bundle["format_version"] != 1:
        raise ToolError("INVALID_BUNDLE")
    identifier(bundle["case_id"])
    if bundle["source_target"] not in ("python", "java"):
        raise ToolError("INVALID_TARGET")
    validate_fingerprints(bundle["fingerprints"])
    if bundle["state"] == "candidate":
        if bundle["approval"] is not None:
            raise ToolError("INVALID_APPROVAL")
    elif bundle["state"] == "approved":
        approval = bundle["approval"]
        if (type(approval) is not dict or approval.keys() != {"reference", "reviewed_at"}
                or type(approval["reference"]) is not str or not approval["reference"].strip()):
            raise ToolError("INVALID_APPROVAL")
        _timestamp(approval["reviewed_at"])
    else:
        raise ToolError("INVALID_BUNDLE_STATE")
    if type(bundle["limitations"]) is not list or any(type(item) is not str for item in bundle["limitations"]):
        raise ToolError("INVALID_BUNDLE")
    responses, rules = bundle["responses"], bundle["applied_rules"]
    if type(responses) is not list or not responses or type(rules) is not list or len(responses) != len(rules):
        raise ToolError("INVALID_BUNDLE_STEPS")
    seen = set()
    for response, rule in zip(responses, rules):
        if (type(response) is not dict or response.keys() != {"step_id", "snapshot"}
                or type(rule) is not dict or rule.keys() != {"step_id", "compare"}):
            raise ToolError("INVALID_BUNDLE_STEPS")
        # step_id 是 schema 的非空字符串，不用于文件名；不可附加 case_id 的路径限制。
        name = response["step_id"]
        if type(name) is not str or not name or name in seen or rule["step_id"] != name:
            raise ToolError("INVALID_BUNDLE_STEPS")
        seen.add(name)
        _validate_config(rule["compare"], "compare")
        _validate_snapshot(response["snapshot"], rule["compare"]["mode"])
    return bundle


def _safe_bytes(value: object, secrets: set[str]) -> bytes:
    projected, issues = safe_projection(value, secrets)
    if issues:
        raise ToolError("SECRET_EXPOSURE")
    return canonical_bytes(projected) + b"\n"


def _publish(parent: int, name: str, raw: bytes) -> None:
    """已经过安全投影的字节在目录描述符内发布，硬链接保证不覆盖。"""
    temporary = ".parity-" + uuid.uuid4().hex
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
        finally:
            os.unlink(temporary, dir_fd=parent)
    except FileExistsError:
        raise ToolError("OUTPUT_EXISTS") from None
    except OSError:
        raise ToolError("OUTPUT_WRITE_FAILED") from None


def write_report(path: Path, value: object, secrets: set[str]) -> None:
    """CLI 的安全报告也排它发布；父目录必须存在，绝不覆盖已有报告。"""
    raw = _safe_bytes(value, secrets)
    path = Path(path)
    if path.name in ("", ".", ".."):
        raise ToolError("UNSAFE_FILE_PATH")
    with open_directory(path.parent) as parent:
        _publish(parent, path.name, raw)


def save_candidate(root: Path, bundle: dict, secrets: set[str]) -> Path:
    """把候选 bundle 安全投影后写入新目录下的 <case_id>.json，拒绝已有输出与 approved 路径。"""
    validate_bundle(bundle)
    if bundle["state"] != "candidate":
        raise ToolError("CANDIDATE_REQUIRED")
    raw = _safe_bytes(bundle, secrets)
    root = Path(root)
    if any(part.lower() == "approved" for part in root.absolute().parts):
        raise ToolError("APPROVED_OUTPUT_FORBIDDEN")
    with open_directory(root.parent) as parent:
        try:
            os.mkdir(root.name, 0o700, dir_fd=parent)
        except FileExistsError:
            raise ToolError("OUTPUT_EXISTS") from None
        directory = os.open(root.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            _publish(directory, bundle["case_id"] + ".json", raw)
        finally:
            os.close(directory)
    return root / (bundle["case_id"] + ".json")


def load_baseline(root: Path, case_id: str, *, approved_only: bool) -> dict:
    """读取并校验基线 bundle，approved_only 时要求其 state 为 approved。"""
    identifier(case_id)
    bundle = validate_bundle(read_document(Path(root) / (case_id + ".json")))
    if bundle["case_id"] != case_id:
        raise ToolError("BASELINE_CASE_MISMATCH")
    if approved_only and bundle["state"] != "approved":
        raise ToolError("APPROVED_BASELINE_REQUIRED")
    return bundle


def compare_bundle(baseline: dict, actual: dict, target: str) -> list[Issue]:
    """校验两份 bundle 的目标、指纹与规则一致，再逐步比较快照并返回差异列表。"""
    validate_bundle(baseline)
    validate_bundle(actual)
    if target not in ("python", "java") or actual["source_target"] != target:
        raise ToolError("BUNDLE_TARGET_MISMATCH")
    if baseline["case_id"] != actual["case_id"]:
        raise ToolError("BASELINE_CASE_MISMATCH")
    for field in ("fingerprints", "applied_rules", "limitations"):
        if canonical_bytes(baseline[field]) != canonical_bytes(actual[field]):
            raise ToolError("BUNDLE_CONTRACT_MISMATCH")
    issues = []
    for left, right, entry in zip(baseline["responses"], actual["responses"], actual["applied_rules"]):
        rules = {key: value for key, value in entry["compare"].items() if key != "alias_paths"}
        for issue in compare_snapshot(left["snapshot"], right["snapshot"], rules, target):
            issues.append(Issue(issue.code, f"$.steps.{entry['step_id']}{issue.path[1:]}", issue.expected, issue.actual))
    return issues
