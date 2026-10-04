"""有界票据验证、专属环境归属核验与一次性执行期保护。"""
import hashlib
import os
import re
import stat
import time
from contextlib import contextmanager
from pathlib import Path

from .format import MAX_JSON_BYTES, canonical_bytes, loads_strict
from .model import ToolError
from .transport import checked_url

FINGERPRINT_KEYS = frozenset({"contract_revision", "fixture_set", "dependency_profile",
                              "schema_heads", "case_sha256", "fixture_sha256"})
_TICKET_KEYS = FINGERPRINT_KEYS | {"schema_version", "environment_id", "prepare_id", "case_id",
    "target", "origin", "prepared_at", "expires_at", "evidence_sha256", "evidence_file", "build",
    "roles", "auth_bypass"}


def identifier(value: object) -> str:
    """校验标识符为受限字符集内的非空字符串并原样返回。"""
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value):
        raise ToolError("INVALID_IDENTIFIER")
    return value


def _text(value: object) -> bool:
    return type(value) is str and bool(value.strip()) and not re.search(r"[\x00-\x1f\x7f]", value)


def validate_fingerprints(value: object) -> dict:
    """校验六个指纹字段的类型、非空与 sha256 形状，返回原字典。"""
    if type(value) is not dict or value.keys() != FINGERPRINT_KEYS:
        raise ToolError("INVALID_FINGERPRINTS")
    for key in ("contract_revision", "fixture_set", "dependency_profile"):
        if not _text(value[key]):
            raise ToolError("INVALID_FINGERPRINTS")
    heads = value["schema_heads"]
    if type(heads) is not list or not heads or not all(_text(item) for item in heads) or len(set(heads)) != len(heads):
        raise ToolError("INVALID_FINGERPRINTS")
    for key in ("case_sha256", "fixture_sha256"):
        if type(value[key]) is not str or not re.fullmatch(r"[a-f0-9]{64}", value[key]):
            raise ToolError("INVALID_FINGERPRINTS")
    canonical_bytes(value)
    return value


@contextmanager
def open_directory(path: Path):
    """逐层打开目录，拒绝符号链接；不随后的字符串解析重新跟随祖先。"""
    path = Path(path).absolute()
    if ".." in path.parts:
        raise ToolError("UNSAFE_FILE_PATH")
    descriptors = []
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(path.anchor, flags)
        descriptors.append(parent)
        for segment in path.parts[1:]:
            parent = os.open(segment, flags, dir_fd=parent)
            descriptors.append(parent)
        yield parent
    except OSError:
        raise ToolError("FILE_ACCESS_ERROR") from None
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _read_at(parent: int, name: str) -> bytes:
    if not _text(name) or name in (".", "..") or "/" in name or "\\" in name:
        raise ToolError("UNSAFE_FILE_PATH")
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise ToolError("INVALID_JSON_FILE")
            if info.st_size > MAX_JSON_BYTES:
                raise ToolError("JSON_SIZE_LIMIT")
            chunks, size = [], 0
            while True:
                chunk = os.read(descriptor, min(65536, MAX_JSON_BYTES - size + 1))
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_JSON_BYTES:
                    raise ToolError("JSON_SIZE_LIMIT")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(descriptor)
    except OSError:
        raise ToolError("FILE_ACCESS_ERROR") from None


def read_document(path: Path) -> object:
    """在目录描述符内安全读取并严格解析一个 JSON 文档。"""
    path = Path(path)
    with open_directory(path.parent) as parent:
        return loads_strict(_read_at(parent, path.name))


def _ticket(value: object) -> dict:
    if type(value) is not dict or value.keys() != _TICKET_KEYS:
        raise ToolError("INVALID_ENVIRONMENT")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1 or value["auth_bypass"] is not False:
        raise ToolError("INVALID_ENVIRONMENT")
    for key in ("environment_id", "prepare_id", "case_id"):
        identifier(value[key])
    target = value["target"]
    if target not in ("python", "java"):
        raise ToolError("INVALID_TARGET")
    checked_url(value["origin"], "/api/v1", {})
    validate_fingerprints({key: value[key] for key in FINGERPRINT_KEYS})
    if type(value["evidence_sha256"]) is not str or not re.fullmatch(r"[a-f0-9]{64}", value["evidence_sha256"]):
        raise ToolError("INVALID_ENVIRONMENT")
    start, end = value["prepared_at"], value["expires_at"]
    if type(start) is not int or type(end) is not int or start < 0 or not 0 < end - start <= 300:
        raise ToolError("INVALID_ENVIRONMENT")
    build, roles = value["build"], value["roles"]
    build_keys = {'kind', 'revision', 'image_id'}
    if target == 'java':
        build_keys |= {'jar_sha256', 'source_sha256'}
        if type(build) is not dict or any(type(build.get(key)) is not str or
                not re.fullmatch(r'[a-f0-9]{64}', build[key])
                for key in ('jar_sha256', 'source_sha256')):
            raise ToolError('INVALID_BUILD')
    if (type(build) is not dict or build.keys() != build_keys
            or build["kind"] != target + "-api" or not all(_text(item) for item in build.values())):
        raise ToolError("INVALID_BUILD")
    if (type(roles) is not dict or roles.keys() != {"api", "worker", "beat"}
            or roles["api"] != target or any(roles[key] not in (None, "python", "java") for key in ("worker", "beat"))):
        raise ToolError("INVALID_ROLES")
    if roles["worker"] and roles["beat"] and roles["worker"] != roles["beat"]:
        raise ToolError("INVALID_ROLES")
    return value


def _inspect_at(parent: int, filename: str) -> tuple[dict, object]:
    ticket = _ticket(loads_strict(_read_at(parent, filename)))
    if ticket["evidence_file"] in (filename, "current-prepare.json", filename + ".used"):
        raise ToolError("INVALID_EVIDENCE")
    raw = _read_at(parent, ticket["evidence_file"])
    if hashlib.sha256(raw).hexdigest() != ticket["evidence_sha256"]:
        raise ToolError("EVIDENCE_HASH_MISMATCH")
    evidence = loads_strict(raw)
    current = loads_strict(_read_at(parent, "current-prepare.json"))
    if (type(current) is not dict or current.keys() != {"prepare_id"}
            or current["prepare_id"] != ticket["prepare_id"]):
        raise ToolError("PREPARATION_SUPERSEDED")
    return ticket, evidence


def inspect_environment(path: Path) -> tuple[dict, object]:
    """只读预检供 CLI 计算 expected；claim 时在同一目录描述符下重新核对。"""
    path = Path(path)
    with open_directory(path.parent) as parent:
        return _inspect_at(parent, path.name)


def claim_environment(path: Path, *, target: str, case_id: str, expected: dict, now: int) -> dict:
    """在 runtime 锁内复核票据绑定、时效与指纹，落地 .used 与 .active 标记后返回票据。"""
    validate_fingerprints(expected)
    identifier(case_id)
    if target not in ("python", "java") or type(now) is not int:
        raise ToolError("INVALID_ENVIRONMENT_ARGUMENTS")
    from .runtime import ensure_inactive, process_identity, runtime_lock, write_control

    path = Path(path)
    with runtime_lock(path.parent):
        ensure_inactive(path.parent)
        with open_directory(path.parent) as parent:
            ticket, _ = _inspect_at(parent, path.name)
            if ticket["case_id"] != case_id or ticket["target"] != target:
                raise ToolError("ENVIRONMENT_BINDING_MISMATCH")
            if not ticket["prepared_at"] <= now < ticket["expires_at"]:
                raise ToolError("ENVIRONMENT_EXPIRED")
            actual = {key: ticket[key] for key in FINGERPRINT_KEYS}
            if canonical_bytes(actual) != canonical_bytes(expected):
                raise ToolError("FINGERPRINT_MISMATCH")
            # 预检 JSON 不提供真实环境授权；必须在本 runtime 锁内查 state/资源。
            from .environment import verify_claim
            verify_claim(path, ticket)
            start_id = process_identity(os.getpid())
            if not start_id:
                raise ToolError("PROCESS_CHECK_FAILED")
            try:
                marker = os.open(path.name + ".used", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=parent)
            except FileExistsError:
                raise ToolError("ENVIRONMENT_ALREADY_USED") from None
            except OSError:
                raise ToolError("ENVIRONMENT_CLAIM_FAILED") from None
            os.close(marker)
        write_control(path.parent, ".active", {"schema_version": 1, "prepare_id": ticket["prepare_id"],
                      "ticket_file": path.name, "pid": os.getpid(), "start_id": start_id}, exclusive=True)
        return ticket


def finish_environment(path: Path) -> None:
    """只完成本进程已领取的准备；崩溃留下 active 需显式 abandon。"""
    from .runtime import process_identity, read_active, remove_control, runtime_lock, write_control

    path = Path(path)
    with runtime_lock(path.parent):
        active = read_active(path.parent)
        if (active is None or active["ticket_file"] != path.name or active["pid"] != os.getpid()
                or active["start_id"] != process_identity(os.getpid())):
            raise ToolError("ACTIVE_OWNERSHIP_MISMATCH")
        with open_directory(path.parent) as parent:
            ticket, _ = _inspect_at(parent, path.name)
        if ticket["prepare_id"] != active["prepare_id"]:
            raise ToolError("ACTIVE_OWNERSHIP_MISMATCH")
        write_control(path.parent, ticket["prepare_id"] + ".completed.json",
                      {"schema_version": 1, "prepare_id": ticket["prepare_id"],
                       "case_id": ticket["case_id"], "completed_at": int(time.time())}, exclusive=True)
        remove_control(path.parent, ".active")
