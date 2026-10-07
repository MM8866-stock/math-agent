"""专属 Compose 的保守编排器；仅在锁内操作记录且双标签核验的资源。"""
import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path

from .evidence import identifier, open_directory, read_document, validate_fingerprints
from .format import canonical_bytes, load_suite, loads_strict
from .model import ToolError
from .runtime import (active_process_alive, ensure_inactive, read_active, read_control,
                      remove_control, runtime_lock, write_control)

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "tools/migration_parity/compose.parity.yml"
REQUESTS = ROOT / "tools/migration_parity/requests"
LABEL = "io.mathagent.parity.environment"
PROJECT_LABEL = "com.docker.compose.project"
KINDS = ("container", "network", "volume")
RESET_COMMANDS = (("down", "--volumes"), ("up", "-d", "--wait", "db", "redis"),
                  ("run", "--rm", "--no-deps", "migrate"),
                  ("run", "--rm", "--no-deps", "seed"),
                  ("up", "-d", "--no-deps", "api"))
_MAX_OUTPUT = 1024 * 1024
# 非默认 fixture 集必须显式在容器内选择；默认集仍是 papers.json。
SEED_PROFILES = ("papers-read-v2", "stage1-rpc-v1", "questions-v1", "stage2-edit-v1",
                "stage2-policy-v1", "stage2-assets-v1", "stage2-delete-v1", "stage2-zjw-review-v1",
                "stage2-review-read-v1", "stage2-review-quarantine-v1",
                "stage2-review-unbound-v1", "stage2-review-write-v1")
# 每个已登记 fixture 集只接受这里逐字节等价的 suite 文件；同一前态的新契约版本并列登记，
# 未知 fixture 集或未登记 suite 仍由 _prepare 拒绝。
REGISTERED_SUITES = {"papers-read-v2": ("stage1-read.json",),
                     "stage1-rpc-v1": ("stage1-rpc.json", "stage1-rpc-v2.json", "stage1-rpc-v3.json"),
                     "questions-v1": ("stage2-query.json",),
                     "stage2-edit-v1": ("stage2-edit.json",),
                     "stage2-policy-v1": ("stage2-policy.json",),
                     "stage2-assets-v1": ("stage2-assets.json",),
                     "stage2-delete-v1": (),
                     "stage2-review-read-v1": ("stage2-review-read.json",),
                     "stage2-review-quarantine-v1": ("stage2-review-quarantine.json",),
                     "stage2-review-unbound-v1": ("stage2-review-unbound.json",),
                     "stage2-review-write-v1": ("stage2-review-write.json",)}


def _seed_command(fixture_set):
    command = ("run", "--rm", "--no-deps", "seed")
    if fixture_set in SEED_PROFILES:
        return (*command, "python", "-m", "tools.migration_parity.env_seed", "seed", fixture_set)
    return command


def _project(value):
    if type(value) is not str or not re.fullmatch(r"mathagent-parity-[a-f0-9]{12}", value):
        raise ToolError("INVALID_PROJECT")
    return value


def compose_argv(state, *args):
    """绝不以 project 名称作为独立的删除授权；调用方先核验完整资源集合。"""
    return ["docker", "compose", "--project-name", _project(state["project"]),
            "--project-directory", state["repo_root"], "--env-file", state["env_file"],
            "--file", state["compose_file"], *args]


def assert_owned(state, resources):
    """包括意外新增与丢失 ID；没有双标签时不推断同名资源属于本工具。"""
    _project(state["project"])
    expected = state["resource_ids"]
    if type(expected) is not dict or set(expected) != set(KINDS):
        raise ToolError("INVALID_RESOURCES")
    seen = {kind: set() for kind in KINDS}
    for resource in resources:
        if type(resource) is not dict or resource.get("kind") not in KINDS:
            raise ToolError("FOREIGN_RESOURCE")
        kind, ident, labels = resource["kind"], resource.get("id"), resource.get("labels")
        if (type(ident) is not str or not ident or type(labels) is not dict
                or labels.get(PROJECT_LABEL) != state["project"]
                or labels.get(LABEL) != state["environment_id"] or ident in seen[kind]):
            raise ToolError("FOREIGN_RESOURCE")
        seen[kind].add(ident)
    if any(type(expected[kind]) is not list or len(expected[kind]) != len(set(expected[kind]))
           or set(expected[kind]) != seen[kind] for kind in KINDS):
        raise ToolError("RESOURCE_SET_CHANGED")


def _endpoint():
    """不接受会随用户默认 context 悄然切换的隐式 daemon。"""
    from urllib.parse import urlsplit

    host = os.environ.get("DOCKER_HOST", "")
    parsed = urlsplit(host)
    if (os.environ.get("DOCKER_CONTEXT") or parsed.scheme != "unix" or parsed.netloc
            or not parsed.path.startswith("/") or ".." in Path(parsed.path).parts
            or parsed.query or parsed.fragment):
        raise ToolError("EXPLICIT_DOCKER_HOST_REQUIRED")
    return host

def _runtime(path, *, creating=False):
    scratch = os.environ.get("PI_SCRATCH_DIR")
    if not scratch or not Path(scratch).is_absolute():
        raise ToolError("SCRATCH_REQUIRED")
    path = Path(path).absolute()
    root = Path(scratch).absolute()
    if ".." in path.parts or ".." in root.parts or path == root or root not in path.parents:
        raise ToolError("UNSAFE_RUNTIME")
    with open_directory(root), open_directory(path.parent):
        pass
    if not creating:
        with open_directory(path) as fd:
            if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
                raise ToolError("INVALID_RUNTIME_MODE")
    return path


def _docker(state, argv, *, timeout=120):
    host = _endpoint()
    env = {key: os.environ[key] for key in ("PATH", "HOME", "DOCKER_HOST")
           if key in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    if host != state["docker_host"]:
        raise ToolError("DOCKER_ENDPOINT_CHANGED")
    try:
        result = subprocess.run(argv, env=env, shell=False, capture_output=True, text=True,
                                timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ToolError("DOCKER_FAILED") from None
    # 绝不输出 Docker stderr/stdout（可能含配置及密码）。
    if result.returncode or len(result.stdout) > _MAX_OUTPUT or len(result.stderr) > _MAX_OUTPUT:
        raise ToolError("DOCKER_FAILED")
    return result.stdout


def _compose(state, *args, timeout=120):
    return _docker(state, compose_argv(state, *args), timeout=timeout)


def _json_output(raw):
    return loads_strict(raw.encode("utf-8"))


def _inspect(state, kind, ident):
    if kind == "container":
        argv = ["docker", "inspect", "--type", "container", ident]
    else:
        argv = ["docker", kind, "inspect", ident]
    data = _json_output(_docker(state, argv))
    if type(data) is not list or len(data) != 1 or type(data[0]) is not dict:
        raise ToolError("INVALID_INSPECT")
    item = data[0]
    actual_id = item.get("Name") if kind == "volume" else item.get("Id")
    labels = (item.get("Config") or {}).get("Labels") if kind == "container" else item.get("Labels")
    if actual_id != ident or type(labels) is not dict:
        raise ToolError("INVALID_INSPECT")
    return {"kind": kind, "id": ident, "labels": labels, "detail": item}


def _inventory(state):
    # 列举 project 下的所有类型，包括停止的容器；另逐个复查原记录，
    # 防止原资源被改掉 project label 后逃出 label 过滤器。
    found = []
    for kind, command in (("container", ["docker", "ps", "-aq", "--no-trunc"]),
                          ("network", ["docker", "network", "ls", "-q", "--no-trunc"]),
                          ("volume", ["docker", "volume", "ls", "-q"])):
        ids = _docker(state, [*command, "--filter", f"label={PROJECT_LABEL}={state['project']}"]).splitlines()
        ids += state["resource_ids"][kind]
        for ident in dict.fromkeys(ids):
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", ident):
                raise ToolError("INVALID_RESOURCE_ID")
            found.append(_inspect(state, kind, ident))
    return found


def _verify(state):
    resources = _inventory(state)
    assert_owned(state, resources)
    return resources


def _reconcile_down(runtime, state):
    """down 可部分成功；只有全量列举证实消失，才从受保护清单移除旧 ID。"""
    surviving = {kind: [] for kind in KINDS}
    for kind, command in (("container", ["docker", "ps", "-aq", "--no-trunc"]),
                          ("network", ["docker", "network", "ls", "-q", "--no-trunc"]),
                          ("volume", ["docker", "volume", "ls", "-q"])):
        all_ids = set(_docker(state, command).splitlines())
        labelled = set(_docker(state, [*command, "--filter", f"label={PROJECT_LABEL}={state['project']}"]).splitlines())
        old = set(state["resource_ids"][kind])
        if labelled - old:
            raise ToolError("RESOURCE_SET_CHANGED")
        for ident in sorted((old & all_ids) | labelled):
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", ident):
                raise ToolError("INVALID_RESOURCE_ID")
            item = _inspect(state, kind, ident)
            if (item["labels"].get(PROJECT_LABEL) != state["project"]
                    or item["labels"].get(LABEL) != state["environment_id"]):
                raise ToolError("FOREIGN_RESOURCE")
            surviving[kind].append(ident)
    state["resource_ids"] = surviving
    write_control(runtime, "state.json", state)
    return any(surviving.values())


def _down(runtime, state):
    error = None
    try:
        _compose(state, "down", "--volumes")
    except ToolError as exc:
        error = exc
    remaining = _reconcile_down(runtime, state)
    if error is not None:
        raise error
    if remaining:
        raise ToolError("RESOURCE_SET_CHANGED")

def _record(state, runtime):
    # 每步新增资源只可延展已记录集合，不得悄悄替换任意容器/网络/卷 ID。
    resources = _inventory(state)
    for kind in KINDS:
        if not set(state["resource_ids"][kind]) <= {r["id"] for r in resources if r["kind"] == kind}:
            raise ToolError("RESOURCE_SET_CHANGED")
    for item in resources:
        if item["labels"].get(PROJECT_LABEL) != state["project"] or item["labels"].get(LABEL) != state["environment_id"]:
            raise ToolError("FOREIGN_RESOURCE")
    state["resource_ids"] = {kind: sorted(item["id"] for item in resources if item["kind"] == kind)
                             for kind in KINDS}
    write_control(runtime, "state.json", state)
    return resources


# 只用来兜住「读到不该读的东西」这类意外，不是安全边界 —— 真正的判据是
# 常规文件 + 0600 + O_NOFOLLOW。runtime.env 只有几百字节，但 compose.yml 会随
# 服务数量增长（加入模型提供方后已到 4110 字节），上限卡在 4096 会让校验无故失败。
_PRIVATE_FILE_LIMIT = 64 * 1024


def _env_digest(path):
    with open_directory(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o777 != 0o600
                    or info.st_size > _PRIVATE_FILE_LIMIT):
                raise ToolError("INVALID_ENV_FILE")
            raw = os.read(fd, _PRIVATE_FILE_LIMIT + 1)
            if len(raw) != info.st_size:
                raise ToolError("INVALID_ENV_FILE")
            return hashlib.sha256(raw).hexdigest()
        finally:
            os.close(fd)


def _api_port() -> str:
    """本 runtime 的宿主回环端口，默认 18000。

    parity 工具只用回环地址，因此端口可配置只是让多套 runtime 能并存（阶段 2 的收口步骤彼此
    独立却共用固定端口，串行等待会把整条路径拖成单线程）；隔离边界不变：仍然是 127.0.0.1。
    """
    value = os.environ.get("PARITY_API_PORT", "18000")
    if re.fullmatch(r"[0-9]{4,5}", value) is None:
        raise ToolError("INVALID_API_PORT")
    return value


def _origin(state) -> str:
    """本 runtime 的 api origin，与创建时记录的端口一致。"""
    return "http://127.0.0.1:" + state["api_port"]


def _state(runtime):
    marker = read_control(runtime, ".parity-runtime.json")
    value = read_control(runtime, "state.json")
    if isinstance(value, dict) and value.get('schema_version') == 2:
        from .java_environment import validate_state
        return validate_state(runtime, marker, value)
    if type(value) is not dict or marker != {"schema_version": 1, "environment_id": value.get("environment_id")}:
        raise ToolError("INVALID_RUNTIME_MARKER")
    keys = {"schema_version", "project", "environment_id", "repo_root", "compose_file", "compose_sha256",
            "runtime_dir", "env_file", "env_sha256", "image", "image_id", "revision", "resource_ids",
            "docker_host", "docker_context", "api_port"}
    if (type(value) is not dict or set(value) != keys or value["schema_version"] != 1
            or not re.fullmatch(r"[a-f0-9]{24}", value["environment_id"])
            or _project(value["project"]) is None
            or value["repo_root"] != str(ROOT) or value["compose_file"] != str(COMPOSE)
            or value["runtime_dir"] != str(runtime) or value["env_file"] != str(runtime / "runtime.env")
            or value["image"] != "mathagent-parity-api:" + value["environment_id"]
            or type(value["revision"]) is not str or not re.fullmatch(r"[a-f0-9]{40}", value["revision"])
            or type(value["image_id"]) is not str or not re.fullmatch(r"sha256:[a-f0-9]{64}|", value["image_id"])
            or type(value["resource_ids"]) is not dict or set(value["resource_ids"]) != set(KINDS)
            or any(type(value["resource_ids"][kind]) is not list for kind in KINDS)
            or type(value["docker_host"]) is not str or not value["docker_host"].startswith("unix:///")
            or value["docker_context"] != ""
            or value["compose_sha256"] != hashlib.sha256(COMPOSE.read_bytes()).hexdigest()
            or value["env_sha256"] != _env_digest(runtime / "runtime.env")):
        raise ToolError("INVALID_RUNTIME_STATE")
    return value


def _init(runtime):
    host = _endpoint()
    runtime = _runtime(runtime, creating=True)
    try:
        runtime.mkdir(mode=0o700)
    except OSError:
        raise ToolError("RUNTIME_EXISTS") from None
    with runtime_lock(runtime):
        env_id = secrets.token_hex(12)
        project = "mathagent-parity-" + secrets.token_hex(6)
        jwt = secrets.token_urlsafe(48)
        fernet = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
        password = secrets.token_urlsafe(32)
        image = "mathagent-parity-api:" + env_id
        values = {"PARITY_PROJECT": project, "PARITY_ENV_ID": env_id, "PARITY_REPO_ROOT": str(ROOT),
                  "PARITY_IMAGE": image, "PARITY_JWT_SECRET": jwt, "PARITY_FERNET_KEY": fernet,
                  "PARITY_DB_PASSWORD": password, "PARITY_API_PORT": _api_port()}
        with open_directory(runtime) as parent:
            fd = os.open("runtime.env", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=parent)
            try:
                data = "".join(f"{key}={value}\n" for key, value in values.items()).encode("ascii")
                os.write(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
        try:
            revision = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                      env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                                      capture_output=True, text=True, check=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            raise ToolError("REVISION_UNAVAILABLE") from None
        if not re.fullmatch(r"[a-f0-9]{40}", revision):
            raise ToolError("REVISION_UNAVAILABLE")
        state = {"schema_version": 1, "project": project, "environment_id": env_id,
                 "repo_root": str(ROOT), "compose_file": str(COMPOSE),
                 "compose_sha256": hashlib.sha256(COMPOSE.read_bytes()).hexdigest(),
                 "runtime_dir": str(runtime), "env_file": str(runtime / "runtime.env"),
                 "env_sha256": _env_digest(runtime / "runtime.env"),
                 "image": image, "image_id": "", "revision": revision,
                 "resource_ids": {kind: [] for kind in KINDS},
                 "docker_host": host,
                 "docker_context": "",
                 "api_port": _api_port()}
        write_control(runtime, ".parity-runtime.json", {"schema_version": 1, "environment_id": env_id}, exclusive=True)
        write_control(runtime, "state.json", state, exclusive=True)
    return {"project": project, "environment_id": env_id}


def _image(state):
    data = _json_output(_docker(state, ["docker", "image", "inspect", state["image"]]))
    if type(data) is not list or len(data) != 1 or type(data[0]) is not dict or not re.fullmatch(r"sha256:[a-f0-9]{64}", data[0].get("Id", "")):
        raise ToolError("INVALID_IMAGE")
    return data[0]["Id"]


def _build(runtime, state):
    if state.get('target') == 'java':
        from .java_environment import build
        return build(runtime, state)
    ensure_inactive(runtime)
    _verify(state)
    if state["image_id"]:
        if _image(state) != state["image_id"]:
            raise ToolError("IMAGE_CHANGED")
        return {"image_id": state["image_id"]}
    _compose(state, "build", "api", timeout=3600)
    state["image_id"] = _image(state)
    write_control(runtime, "state.json", state)
    return {"image_id": state["image_id"]}


def _prepared_case(cases, case_id):
    identifier(case_id)
    suite = load_suite(canonical_bytes(read_document(cases)))
    case = next((item for item in suite["cases"] if item["case_id"] == case_id), None)
    if case is None:
        raise ToolError("CASE_NOT_FOUND")
    return suite, case


def registered_suite_matches(suite, case, case_id):
    """已登记 fixture 集只接受登记文件逐字节等价的 suite；未登记集交由 SEED_PROFILES 白名单把关。"""
    names = REGISTERED_SUITES.get(suite["fixture_set"])
    if names is None:
        return True
    return any(registered_suite == suite and registered_case == case
               for registered_suite, registered_case in
               (_prepared_case(REQUESTS / name, case_id) for name in names))


def _api_check(state, resources):
    api = [item for item in resources if item["kind"] == "container" and
           item["labels"].get("com.docker.compose.service") == "api"]
    if len(api) != 1:
        raise ToolError("API_NOT_READY")
    detail = api[0]["detail"]
    if detail.get("Image") != state["image_id"]:
        raise ToolError("IMAGE_CHANGED")
    ports = (detail.get("NetworkSettings") or {}).get("Ports") or {}
    if (ports.get("8000/tcp") != [{"HostIp": "127.0.0.1", "HostPort": state["api_port"]}]
            or (detail.get("State") or {}).get("Health", {}).get("Status") != "healthy"):
        raise ToolError("API_NOT_READY")
    services = [item["labels"].get("com.docker.compose.service") for item in resources if item["kind"] == "container"]
    if any(service not in ("db", "redis", "api") for service in services) or services.count("api") != 1:
        raise ToolError("UNEXPECTED_ROLE")
    # 不回传配置全文；容器内仅允许固定非秘密投影。
    code = ("import json,os,urllib.parse; "
            "u=urllib.parse.urlsplit(os.environ['DATABASE_URL_SYNC']); "
            "print(json.dumps({'db_host':u.hostname,'db_name':u.path.lstrip('/'),"
            "'storage':os.environ.get('STORAGE_ROOT'), 'algorithm':os.environ.get('JWT_ALGORITHM'),"
            "'bypass':os.environ.get('AUTH_BYPASS_FOR_TEST'),"
            "'redis_host':urllib.parse.urlsplit(os.environ['REDIS_URL']).hostname}))")
    config = _json_output(_docker(state, ["docker", "exec", api[0]["id"], "python", "-c", code]))
    if config != {"db_host": "db", "db_name": "questionbank_parity", "storage": "/workspace/backend/storage",
                  "algorithm": "HS256", "bypass": "0", "redis_host": "redis"}:
        raise ToolError("INVALID_API_SETTINGS")


def _readback(state, fixture_set='papers-v1'):
    raw = _compose(state, "run", "--rm", "--no-deps", "seed", "python", "-m",
                   "tools.migration_parity.env_seed", "readback",
                   *([fixture_set] if fixture_set in SEED_PROFILES else []), timeout=180)
    document = _json_output(raw)
    if (type(document) is not dict or type(document.get("schema_heads")) is not list
            or type(document.get("fixture_sha256")) is not str or type(document.get("readback")) is not dict):
        raise ToolError("INVALID_READBACK_EVIDENCE")
    # 独立读取 Redis 队列状态，种子输入绝不作为读回证据。
    redis = _compose(state, "exec", "-T", "redis", "redis-cli", "DBSIZE").strip()
    if redis != "0":
        raise ToolError("REDIS_NOT_EMPTY")
    document["redis_dbsize"] = 0
    canonical_bytes(document)
    return document


def verify_claim(path, ticket):
    """领取票据前重验真实 runtime 与 API；不得让复制的 JSON 自成锁域。"""
    runtime = _runtime(Path(path).parent)
    state = _state(runtime)
    if state.get('target') == 'java':
        from .java_environment import verify_claim as java_claim
        return java_claim(path, state, ticket)
    if (Path(path).name != ticket["prepare_id"] + "-environment.json"
            or ticket["environment_id"] != state["environment_id"]
            or ticket["origin"] != _origin(state)
            or ticket["target"] != "python"
            or ticket["build"] != {"kind": "python-api", "revision": state["revision"],
                                   "image_id": state["image_id"]}
            or ticket["roles"] != {"api": "python", "worker": None, "beat": None}
            or not state["image_id"]):
        raise ToolError("ENVIRONMENT_BINDING_MISMATCH")
    if _image(state) != state["image_id"]:
        raise ToolError("IMAGE_CHANGED")
    _api_check(state, _verify(state))


def _prepare(runtime, state, target, cases, case_id):
    if state.get('target') == 'java':
        if target != 'java':
            raise ToolError('ENVIRONMENT_BINDING_MISMATCH')
        from .java_environment import prepare
        return prepare(runtime, state, cases, case_id)
    if target != "python":
        raise ToolError("TARGET_NOT_AVAILABLE" if target == "java" else "INVALID_TARGET")
    ensure_inactive(runtime)
    suite, case = _prepared_case(cases, case_id)
    if suite["fixture_set"] not in ("papers-v1",) + SEED_PROFILES or suite["dependency_profile"] != "none-v1":
        raise ToolError("PREPARATION_PROFILE_UNAVAILABLE")
    if not registered_suite_matches(suite, case, case_id):
        raise ToolError('PREPARATION_PROFILE_UNAVAILABLE')
    if not state["image_id"] or _image(state) != state["image_id"]:
        raise ToolError("IMAGE_NOT_BUILT")
    resources = _verify(state)
    # 先废弃 current；以后任何一步失败都没有可用的新票据。
    remove_control(runtime, "current-prepare.json")
    if resources:
        _down(runtime, state)
    try:
        for command in RESET_COMMANDS[1:]:
            if command == ("run", "--rm", "--no-deps", "seed"):
                command = _seed_command(suite["fixture_set"])
            _compose(state, *command, timeout=300)
            resources = _record(state, runtime)
        _compose(state, "up", "-d", "--wait", "--no-deps", "api", timeout=180)
        resources = _record(state, runtime)
        _api_check(state, resources)
        readback = _readback(state, suite['fixture_set'])
        expected = {key: suite[key] for key in ("contract_revision", "fixture_set", "dependency_profile")}
        expected.update(schema_heads=readback["schema_heads"], fixture_sha256=readback["fixture_sha256"],
                        case_sha256=hashlib.sha256(canonical_bytes(case)).hexdigest())
        validate_fingerprints(expected)
        prepare_id = secrets.token_hex(16)
        evidence_file = prepare_id + "-readback.json"
        ticket_file = prepare_id + "-environment.json"
        write_control(runtime, evidence_file, readback, exclusive=True)
        raw = (runtime / evidence_file).read_bytes()
        now = int(time.time())
        ticket = {"schema_version": 1, "environment_id": state["environment_id"],
                  "prepare_id": prepare_id, "case_id": case_id, "target": "python",
                  "origin": _origin(state), "prepared_at": now, "expires_at": now + 300,
                  **expected, "evidence_sha256": hashlib.sha256(raw).hexdigest(),
                  "evidence_file": evidence_file,
                  "build": {"kind": "python-api", "revision": state["revision"], "image_id": state["image_id"]},
                  "roles": {"api": "python", "worker": None, "beat": None}, "auth_bypass": False}
        write_control(runtime, ticket_file, ticket, exclusive=True)
        write_control(runtime, "current-prepare.json", {"prepare_id": prepare_id})
        return {"ticket": str(runtime / ticket_file), "prepare_id": prepare_id}
    except BaseException:
        # best-effort 刷新 partial resource IDs；若 Docker 不可用，旧 state 不会授权删除新资源。
        try:
            _record(state, runtime)
        except (ToolError, OSError):
            pass
        raise


def _abandon(runtime, state, prepare_id, confirmed):
    if not confirmed:
        raise ToolError("ABANDON_CONFIRMATION_REQUIRED")
    identifier(prepare_id)
    active = read_active(runtime)
    if active is None or active["prepare_id"] != prepare_id or active_process_alive(active):
        raise ToolError("CASE_ACTIVE")
    if active["ticket_file"] != prepare_id + "-environment.json":
        raise ToolError("ENVIRONMENT_BINDING_MISMATCH")
    ticket = read_control(runtime, active["ticket_file"])
    if (type(ticket) is not dict or ticket.get("prepare_id") != prepare_id
            or ticket.get("environment_id") != state["environment_id"]):
        raise ToolError("ENVIRONMENT_BINDING_MISMATCH")
    current = read_control(runtime, "current-prepare.json")
    if current != {"prepare_id": prepare_id}:
        raise ToolError("PREPARATION_SUPERSEDED")
    resources = _verify(state)
    api = [r for r in resources if r["kind"] == "container" and r["labels"].get("com.docker.compose.service") == "api"]
    if len(api) != 1:
        raise ToolError("API_NOT_OWNED")
    _compose(state, "stop", "api")
    _record(state, runtime)
    remove_control(runtime, "current-prepare.json")
    write_control(runtime, prepare_id + ".abandoned.json", {"prepare_id": prepare_id}, exclusive=True)
    remove_control(runtime, ".active")
    return {"prepare_id": prepare_id, "abandoned": True}


def _destroy(runtime, state):
    ensure_inactive(runtime)
    resources = _verify(state)
    remove_control(runtime, "current-prepare.json")
    if resources:
        _down(runtime, state)

    return {"destroyed": True, "evidence_retained": True}

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        """参数错误统一抛 INVALID_ARGUMENTS，不打印用法文本。"""
        raise ToolError("INVALID_ARGUMENTS")


def main(argv=None):
    """按子命令分发 init/build/status/destroy/prepare-case/abandon-case，失败只输出稳定错误码并返回 2。"""
    if sys.version_info < (3, 11):
        print("PYTHON_VERSION_UNSUPPORTED", file=sys.stderr)
        return 2
    parser = _Parser(description="隔离 HTTP 契约验收环境")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for name in ("init", "build", "status", "destroy", "prepare-case", "abandon-case"):
        sub = commands.add_parser(name)
        sub.add_argument("--runtime", type=Path, required=True)
        if name == 'init':
            sub.add_argument('--target', choices=('python', 'java'), default='python')
        if name == "prepare-case":
            sub.add_argument("--target", required=True)
            sub.add_argument("--cases", type=Path, required=True)
            sub.add_argument("--case-id", required=True)
        if name == "abandon-case":
            sub.add_argument("--prepare-id", required=True)
            sub.add_argument("--confirm-abandon", action="store_true")
    try:
        args = parser.parse_args(argv)
        if args.command == "init":
            if args.target == 'java':
                from .java_environment import init
                result = init(args.runtime)
            else:
                result = _init(args.runtime)
        else:
            runtime = _runtime(args.runtime)
            with runtime_lock(runtime):
                state = _state(runtime)
                if args.command == "build":
                    result = _build(runtime, state)
                elif args.command == "status":
                    _verify(state)
                    result = {"project": state["project"], "environment_id": state["environment_id"],
                              "image_id": state["image_id"], "resource_ids": state["resource_ids"],
                              "active": read_active(runtime) is not None}
                elif args.command == "destroy":
                    result = _destroy(runtime, state)
                elif args.command == "prepare-case":
                    result = _prepare(runtime, state, args.target, args.cases, args.case_id)
                else:
                    result = _abandon(runtime, state, args.prepare_id, args.confirm_abandon)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (ToolError, OSError, ValueError, KeyError, TypeError) as exc:
        code = exc.code if isinstance(exc, ToolError) else "ENVIRONMENT_ERROR"
        print(json.dumps({"error": {"code": code}}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
