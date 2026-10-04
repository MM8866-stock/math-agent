"""S1-05 私有 Python RPC 引导：只在隔离 java 容器内由 IT 启动。

一次性 stdin JSON 提供 DSN 口令、JWT 密钥、回环端口、故障模式与故障目录；
一次性 stdin JSON 提供 DSN 口令、JWT 密钥、回环端口、故障模式与故障目录；
不读 pytest/conftest，不提供公共 CLI，不写业务数据；连接用生产等价的应用账号
（全部业务表 SELECT + 行锁表 UPDATE，无 INSERT/DELETE/DDL），与 Java 应用一致。
"""
import asyncio
import json
import os
from pathlib import Path
import re
import sys

MAX_INPUT = 65536
FAULTS = ("", "pause_after_auth", "pause_before_query", "pause_before_encode",
          "cancel", "corrupt_detail", "oversize_detail", "unknown_detail")
BIND = "127.0.0.1:18004"
RUN_ID = re.compile(r"mathagent-test-[a-f0-9]{12}")
HEX64 = re.compile(r"[a-f0-9]{64}")


def values(payload):
    """校验 stdin 载荷的字段、口令形状与运行标识，返回隔离进程的环境变量字典。"""
    from tools.migration_parity.test_env_policy import fields, require
    fields(payload, "bind fault fault_dir jwt_secret password run_id")
    require(type(payload["run_id"]) is str and RUN_ID.fullmatch(payload["run_id"]) is not None)
    for name in ("password", "jwt_secret"):
        require(type(payload[name]) is str and HEX64.fullmatch(payload[name]) is not None)
    require(payload["fault"] in FAULTS and payload["bind"] == BIND)
    directory = Path(payload["fault_dir"])
    require(directory.is_absolute() and ".." not in directory.parts and not directory.is_symlink()
            and directory.is_dir())
    require(Path("/test-storage/.runtime-id").read_text() == payload["run_id"])
    authority = "test_java_app:" + payload["password"] + "@pg:5432/questionbank_java_test"
    return dict(POSTGRES_USER="test_java_app", POSTGRES_PASSWORD=payload["password"],
                POSTGRES_DB="questionbank_java_test",
                DATABASE_URL_ASYNC="postgresql+asyncpg://" + authority,
                DATABASE_URL_SYNC="postgresql+psycopg2://" + authority,
                REDIS_URL="redis://redis:6379/1", STORAGE_ROOT="/test-storage",
                JWT_SECRET=payload["jwt_secret"], AUTH_BYPASS_FOR_TEST="0", ENV="test",
                MODEL_HUB_SPLIT_REDIS_URL="redis://redis:6379/1",
                MODEL_HUB_SPLIT_REDIS_PREFIX=payload["run_id"] + ":")


def main():
    """读一次性载荷、清空宿主环境、装配隔离配置后按回环地址启动 RPC 服务；失败返回 2。"""
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError
        # -I 不把 cwd 放进 sys.path：必须在任何 tools.* 导入之前显式加入代码根。
        sys.path[:0] = ["/workspace", "/workspace/backend"]
        from tools.migration_parity.test_docker_state import pairs
        payload = json.loads(raw, object_pairs_hook=pairs)
        os.environ.clear()
        if not Path("/.dockerenv").is_file():
            raise ValueError
        configured = values(payload)
        os.environ.update(configured)
        os.environ["PYTHON_RPC_FAULT"] = payload["fault"]
        os.environ["PYTHON_RPC_FAULT_DIR"] = payload["fault_dir"]
        from app._isolated_settings import arm
        arm(configured, reference=True)
        from app.config import settings
        if settings.POSTGRES_DB != "questionbank_java_test":
            raise ValueError
        if any(name.endswith("conftest") or name == "pytest" for name in sys.modules):
            raise ValueError
        from app.rpc import faults, server
        faults.mode()  # 非法模式在监听前 fail closed
        server.validate_bind(payload["bind"])
        print("RPC_READY " + payload["bind"], flush=True)
        asyncio.run(server.serve(payload["bind"]))
    except Exception:
        print("TEST_JAVA_RPC_REFUSED", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
