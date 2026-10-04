# 双实现 HTTP 契约隔离环境实施计划

> **执行说明**：第 5 批；前置为第 1–4 批。保留原 Task 7/8 编号。先完成无 Docker 的安全单测，再在明确授权后实测专属环境；未授权时停在静态/单测交付点。

**Goal / 目标：** 建成可核验、可恢复且不会操作日常资源的独立 Python 验收环境。

**Architecture / 架构：** 独立 Compose 管理数据库、Redis、storage 和 API；复用第 1 批的样本，每个 case 恢复后独立读回，向第 4 批的核心提供一次性票据。环境编排不进入 HTTP 核心。

**Tech Stack / 技术栈：** Python 标准库、Docker Compose、既有 backend/Dockerfile、Alembic、pgvector:pg16、Redis 7；仅容器 seed 使用后端已有 psycopg2。

**Spec / 设计依据：** [工具设计](../../../specs/2026-09-27-Java迁移HTTP录制对比工具设计.md)；[总览](../README.md)第 4 节；[工作流与基线计划](../step4-工作流与基线/README.md)。

**日期：** 2026-09-28。**状态：** Task 7/8 的无 Docker 代码与模拟测试已实现；2026-09-29 在用户授权下完成一次真实环境执行（构建、Alembic、样本入库/读回、十用例录制与同侧重复、反例检出，随后 `destroy`），并修复 `api` 仅挂 internal 网络导致端口无法发布的缺陷；approved 基线与 `compare` 未执行。源码起点 `09d6d5ed055ba52c5a9a452f6c0df124d4cb938c`；实际检查见[step5 实施记录](../../../reports/2026-09-28-双实现HTTP契约隔离环境实施记录.md)与[阶段 0 清单与契约套件编排实施记录](../../../reports/2026-09-29-阶段0清单与契约套件编排实施记录.md)。

## Global Constraints / 全局约束

- 继承总览全部约束；不 include/extends 日常 Compose，不复制日常 .env，不修改业务模型/迁移/服务脚本。
- “不使用 `AUTH_BYPASS_FOR_TEST`”；设置 AUTH_BYPASS_FOR_TEST=0，HS256 专用密钥不少于 32 字节。
- 真实资源仅限显式 scratch runtime 对应的随机 Compose project；同一用例执行期间不能恢复或销毁。
- Alembic 是唯一建表入口；不从日常库复制数据，不调用供应商，不新增后端依赖。

## Review Focus / 本批测试

对应[测试清单](../step1-测试先行/README.md)：外来资源/篡改标签在 stop/down 前拒绝；参数化 SQL；不以 seed 输入冒充读回证据；新准备使旧票据失效；active 执行阻止重置；中途失败不发票据。

## Task 7：专属 Compose 与受保护的资源生命周期

**Files**：创建 `tools/migration_parity/compose.parity.yml`、`environment.py`、`prepare_environment.sh`、`tests/test_environment.py`；修改 README。未写全路径的文件均位于 `tools/migration_parity/`。

**Interfaces**：消费安全输出；产出 compose_argv、assert_owned 与环境 CLI init/build/status/destroy。prepare-case 在本批 Task 8 接通。

- [x] **Step 1：先写不能操作其他资源的测试。**

```python
import copy
import unittest
from tools.migration_parity.environment import compose_argv, assert_owned
from tools.migration_parity.model import ToolError

class EnvironmentTests(unittest.TestCase):
    def test_refuse_foreign_resource_before_reset(self):
        state = {"project": "mathagent-parity-0123456789ab", "environment_id": "unit-env",
                 "resource_ids": ["container-1"]}
        resource = {"id": "container-1", "labels": {
            "com.docker.compose.project": state["project"],
            "io.mathagent.parity.environment": "unit-env"}}
        assert_owned(state, [resource])
        for key, value in [("com.docker.compose.project", "math-agent"),
                           ("io.mathagent.parity.environment", "other-env")]:
            bad = copy.deepcopy(resource)
            bad["labels"][key] = value
            with self.assertRaises(ToolError):
                assert_owned(state, [bad])
        with self.assertRaises(ToolError):
            assert_owned(dict(state, project="math-agent"), [resource])
```

同时 patch subprocess.run，调用 destroy，在 inspect 返回错误标签时断言没有执行 down/rm/stop；不能只测布尔函数而不测调用顺序。

- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_environment -v`，预期缺少编排器，不调用真实 Docker。
- [x] **Step 3：定义独立 Compose。** project 为 mathagent-parity- 加随机 12 位十六进制，API 默认只映射 127.0.0.1:18000，db/redis 无宿主端口；不指定 external volume/container_name。服务/网络/卷都有工具标签和 Compose project 标签。

```yaml
name: ${PARITY_PROJECT:?}
x-labels: &labels
  io.mathagent.parity.environment: ${PARITY_ENV_ID:?}
x-api-env: &api-env
  ENV: development
  AUTH_BYPASS_FOR_TEST: "0"
  JWT_ALGORITHM: HS256
  JWT_SECRET: ${PARITY_JWT_SECRET:?}
  MODEL_SECRET_ENCRYPTION_KEY: ${PARITY_FERNET_KEY:?}
  MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS: "[]"
  DATABASE_URL_ASYNC: postgresql+asyncpg://postgres:${PARITY_DB_PASSWORD:?}@db:5432/questionbank_parity
  DATABASE_URL_SYNC: postgresql+psycopg2://postgres:${PARITY_DB_PASSWORD:?}@db:5432/questionbank_parity
  REDIS_URL: redis://redis:6379/0
  STORAGE_ROOT: /workspace/backend/storage
  MINERU_TOKEN: ""
  LLM_API_KEY: ""
  SILICONFLOW_API_KEY: ""
  PGHOST: db
  PGPORT: "5432"
  PGUSER: postgres
  PGDATABASE: questionbank_parity
  PGPASSWORD: ${PARITY_DB_PASSWORD:?}
services:
  db:
    image: pgvector/pgvector:pg16
    labels: *labels
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: ${PARITY_DB_PASSWORD:?}
      POSTGRES_DB: questionbank_parity
    volumes: ["db_data:/var/lib/postgresql/data"]
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres -d questionbank_parity"]
      interval: 2s
      timeout: 2s
      retries: 30
  redis:
    image: redis:7
    labels: *labels
    volumes: ["redis_data:/data"]
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 2s
      timeout: 2s
      retries: 30
  api:
    image: ${PARITY_IMAGE:?}
    build:
      context: ${PARITY_REPO_ROOT:?}
      dockerfile: backend/Dockerfile
    labels: *labels
    environment: *api-env
    command: ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
    ports: ["127.0.0.1:${PARITY_API_PORT:-18000}:8000"]
    volumes: ["storage_data:/workspace/backend/storage"]
  migrate:
    image: ${PARITY_IMAGE:?}
    labels: *labels
    environment: *api-env
    command: ["alembic", "upgrade", "head"]
  seed:
    image: ${PARITY_IMAGE:?}
    labels: *labels
    environment:
      <<: *api-env
      PYTHONPATH: /parity:/workspace/backend
    command: ["python", "-m", "tools.migration_parity.env_seed", "seed"]
    volumes:
      - storage_data:/workspace/backend/storage
      - ${PARITY_REPO_ROOT:?}/tools:/parity/tools:ro
volumes:
  db_data:
    labels: *labels
  redis_data:
    labels: *labels
  storage_data:
    labels: *labels
networks:
  default:
    internal: true
    labels: *labels
```

> 隔离网络说明（2026-09-29 补充）：Docker 不允许仅处于 `internal` 网络的容器发布端口，因此实际 `compose.parity.yml` 让 `api` 额外附加一个非 internal 的 `edge` 网络承载宿主回环端口，`db`/`redis` 仍只在 `internal` 网络内互相访问；缺少该网络时 `prepare-case` 会以 `API_NOT_READY` 失败。文件本身是唯一事实源，本节片段仅示意初始形态。

首次 build 复用完整后端 Dockerfile 的已有依赖，不复制精简依赖；只构建 mathagent-parity-api:<environment-id>，不覆盖日常镜像。记录 image ID，prepare 时不重复联网构建。

- [x] **Step 4：实现固定 argv、锁与归属证明。** runtime 为会话 scratch 子目录；init 拒绝外来 marker、symlink、repo 根或业务 storage，要求显式本机 Unix socket `DOCKER_HOST`，不接受隐式默认 context。生成随机 ID/project/JWT/Fernet/DB 测试秘密，目录 0700、runtime.env 0600。Compose 子进程仅继承 PATH/HOME/DOCKER_HOST 和显式 runtime.env；不继承整份宿主环境，禁止 shell=True。删除前核验完整 ID/双标签；部分 down 失败只在全量列举证实旧 ID 消失且存活资源标签仍正确时更新 state，不能核验则拒绝重试。

```python
def compose_argv(state, *args):
    return ["docker", "compose", "--project-name", state["project"],
            "--project-directory", state["repo_root"],
            "--env-file", state["env_file"], "--file", state["compose_file"], *args]
```

state 记录 compose SHA256、repo 实路径、镜像/容器/网络/卷 ID。操作取得 runtime 锁；stop/destroy 前重新 inspect 完整资源集合，同时匹配 state 与两组标签；文件/project 变化拒绝。禁止 prune、全局 down、FLUSHALL；不按名称前缀删除。原始 inspect/config/env 不写报告，仅安全投影必要 ID/标签/端口/角色。

- [x] **Step 5：实现薄 shell 入口。** 不 source runtime.env、不 eval；选择 PARITY_PYTHON 或 macOS penv，环境 CLI 校验 Python >=3.11。包装器如下：

```bash
#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
PY="${PARITY_PYTHON:-}"
if [[ -z "$PY" && -x "$HOME/.local/bin/penv" ]]; then
  PY="$("$HOME/.local/bin/penv" --path)"
fi
[[ -n "$PY" ]] || { echo "请设置 PARITY_PYTHON（Python >=3.11）" >&2; exit 2; }
cd "$ROOT"
exec "$PY" -S -m tools.migration_parity.environment "$@"
```

CLI 支持 init/build/status/destroy --runtime DIR；destroy 仅销毁专属资源并保留证据。端口占用失败，不杀占用者。

- [ ] **Step 6：静态/模拟检查已完成；真实基础设施检查待授权。** mock 检查外来卷、改标签、改文件、重复 init、锁冲突。只给本批 prepare_environment.sh 设置可执行权限并执行 bash -n，run_suite.sh 在第 6 批创建。授权后 init/build，再用 compose_argv(state, "config", "--format", "json") 在内存检查配置及 db/redis 健康，无宿主 5432/6379 映射，不打印含秘密的展开配置。
- [ ] **Step 7：按授权提交。**

```bash
git add tools/migration_parity/compose.parity.yml tools/migration_parity/environment.py tools/migration_parity/prepare_environment.sh tools/migration_parity/tests/test_environment.py tools/migration_parity/README.md
git commit -m "feat(契约工具): 增加专属Compose与资源归属保护"
```

## Task 8：样本入库、独立读回与逐用例准备

**Files**：创建 `tools/migration_parity/env_seed.py`；修改 environment/evidence/cli、tests/test_seed.py、tests/test_environment.py、tests/test_records.py、README。第 1 批已有 build_pdf/papers.json，不另造样本。

**Interfaces**：消费资源保护、build_pdf 与 papers-v1；产出 seed(connection, storage, fixture)、readback(connection, storage, fixture)、prepare_case(runtime, target, suite, case_id)。psycopg2 仅在容器 main 连接分支导入，标准库单测导入 env_seed 不加载驱动。

- [x] **Step 1：先扩充安全与恢复测试。** 保留原 PDF 确定性测试；在 test_seed 用 cursor spy 固定参数绑定，输入标题 `x'); DROP TABLE papers; --` 只能出现在 execute 的 params，不能进入 SQL。模拟错误库名、错误 title/sha 读回，必须 ToolError；test_environment mock 固定 prepare 顺序、Java 目标拒绝、active 拒绝、中途失败无票据；test_records 固定 current-prepare 改变后旧票据拒绝。
- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_seed tools.migration_parity.tests.test_environment tools.migration_parity.tests.test_records -v`；新增项应因 env_seed/prepare/active 行为未实现失败，不要求真实数据库。
- [x] **Step 3：参数化 seed。** main 只用 PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD，要求库名 questionbank_parity；调用者先验 Docker label，再 SELECT current_database()。files/papers/import_jobs/audit_events 须为空。专属 storage 写固定 PDF、算 hash/size；事务插入 File 与两条 Paper，version=1，固定日期，nullable 不填。

```python
FILE_INSERT = """
INSERT INTO files (id, storage_key, original_filename, mime_type,
                   size_bytes, sha256, file_type, created_at)
VALUES (%s, %s, %s, 'application/pdf', %s, %s, 'standard_pdf', %s)
"""
PAPER_INSERT = """
INSERT INTO papers (id, paper_title, source_provider, subject,
                    standard_file_id, content_hash, version, created_at, updated_at)
VALUES (%s, %s, 'local_upload', 'math', %s, %s, 1, %s, %s)
"""
```

不造表、不 TRUNCATE、不造成功 ImportJob；因此列表为空，详情/PDF 可读。失败回滚并删除本次创建的固定文件；路径必须解析在 storage 内。

- [x] **Step 4：独立读回并生成指纹。** 重查 files/papers 的 ID/标题/版本/文件/hash/日期/nullable，再读实际字节；与样本逐项比，不返回 seed 输入当证据。读 `SELECT version_num FROM alembic_version ORDER BY version_num` 和控制行稳定字段；控制行非空，保留迁移语义。import_jobs/audit_events/model_providers 为 0，专属 Redis `redis-cli DBSIZE` 为 0。fixture_sha256 来自规范化实际业务行、稳定控制字段、文件哈希；不含环境 ID/密码/容器时刻，只排除控制行自动时间，保留业务样本日期并转 UTC ISO8601。
- [x] **Step 5：接通 prepare-case。** 支持 `prepare-case --runtime DIR --target python --cases FILE --case-id ID`；校验用例/镜像/state/labels 后依次执行：

```python
RESET_COMMANDS = [
    ("down", "--volumes"),
    ("up", "-d", "--wait", "db", "redis"),
    ("run", "--rm", "--no-deps", "migrate"),
    ("run", "--rm", "--no-deps", "seed"),
    ("up", "-d", "--no-deps", "api"),
]
```

首次无资源不 down；后续仅在归属/active 检查后删除本随机 project 三个测试卷，保留镜像/scratch。各创建步骤记录 ID，失败/超时不发票据。API 就绪后用同镜像 seed 执行 readback；通过 Docker exec 核对真实 settings，仅输出 URL host/db、storage、算法/旁路，核对端口且无 worker/beat。生成新 readback 和 5 分钟启动有效期票据，environment_id 沿用、prepare_id 新建。java 目标在重置前 TARGET_NOT_AVAILABLE，不将 Python 改标为 Java。

- [x] **Step 6：连接执行期保护。** 同一短期文件锁保护 current-prepare/claim/reset；prepare 开始先废弃旧 current，完成才原子发布新 ID；票据/evidence 以 prepare_id 命名放 runtime 同目录。claim 写带核心 PID/启动标识的 .active，finally 写完成标记并移除；prepare/destroy 遇 active 拒绝。崩溃后经用户确认，abandon-case --runtime DIR --prepare-id ID 验证核心已退出、停止专属 API 并废弃票据，才允许恢复。
- [ ] **Step 7：本地单测已运行；真实两次恢复待授权。** 全部新增单测通过；授权后 prepare，修改专属库标题/测试 PDF，再 prepare：fixture 指纹相同而 prepare ID 不同。只操作本工具容器，不连接日常 5432/6379。没有授权则如实保留“真实恢复未验证”。
- [ ] **Step 8：按授权提交。**

```bash
git add tools/migration_parity/env_seed.py tools/migration_parity/environment.py tools/migration_parity/evidence.py tools/migration_parity/cli.py tools/migration_parity/tests/test_seed.py tools/migration_parity/tests/test_environment.py tools/migration_parity/tests/test_records.py tools/migration_parity/README.md
git commit -m "feat(契约工具): 接通独立读回与逐用例恢复"
```

## 本批验收与停止点

```bash
PY="$("$HOME/.local/bin/penv" --path)"
export TMPDIR="$PI_SCRATCH_DIR"
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
bash -n tools/migration_parity/prepare_environment.sh
```

本批代码与无 Docker 测试已实施；真实资源、Alembic、库读回及两次恢复未运行，不能登记环境已验收。第 6 批真实接口验收以前述真实环境检查通过为前置，见[Python 验收计划](../step6-Python验收/README.md)。
