# S1-02c Python 隔离 Docker 闭环验证

- 日期：2026-10-03
- 状态：Python 专属资源 create/run/destroy 已实测；不代表整个 S1-02 或 Java 验收完成。
- 关联计划：[阶段 1 Java 基座与最小 RPC 实施计划](../plans/2026-09-23-Java后端迁移计划/2026-09-29-阶段1-Java基座与最小RPC实施计划.md)。
- 核对依据：本次工作区源码及专属 Docker 运行读回；按要求未运行 Git、未提交。

## 实际交付

`tools/migration_parity/test_docker_environment.py` 是独立、显式启用的 Docker adapter；原 `test_environment` 的资源无关/default-deny 接口不变。

- 每个 runtime 建立内部 network、pg/redis/python 三个 container 和 pgdata/redisdata/storage 三个 volume；不发布端口、不挂宿主 bind、不复用日常或 parity 资源。
- v2 envelope 记录 Docker host、完整物理 ID、image ID、创建时间及闭合 mounts；每次执行/删除核验双 ownership labels、精确 inventory、network、mount、安全选项。逻辑 v1 contract 不冒充 Docker inspect。
- runtime 目录 0700，manifest/credentials 0600；descriptor-relative、no-symlink、有界 JSON、拒绝重复键/额外文件。凭据经 stdin 传给 worker，不放测试命令行。PG 初始化管理员密码通过 Docker 环境传递，不进入 argv。
- Python container 为非 root、只读 rootfs、cap-drop ALL、no-new-privileges、固定 tmpfs/资源上限。构建上下文仅包含选定 Python 树和 requirements/Alembic/pytest 配置，无 `.env`、宿主 venv 或 bind。
- 每次 run 持有目录 flock，写持久 active，再执行 preflight；成功、失败都 stop/读回 stopped/start 来清除 container 内全部后代，之后才清 active。未能完成 fencing 时保持 active，显式 `recover` 才可恢复。
- create/rm 先写 pending intent；Docker 响应丢失后，`destroy` 按精确名称、双标签、创建时点、image 及物理 ID 读回恢复删除。不会凭“命令超时”推断资源不存在。创建失败不会自动重试/接管普通资源；调用 `destroy` 清理 creating runtime。
- ready runtime 的 destroy 在物理 ownership 核验之外，仍须 fresh DB/head/Redis/storage 读回，并对 preflight 进程做 fencing；读回失败、文件损坏或标签/物理关系不一致均 fail closed。已过期但结构/身份仍完整的 contract 仅可用于 cleanup 读回，不能继续 run；具体边界见下文 P2 收敛记录。creating/destroying 的中断清理按已落盘 intent 和剩余物理资源恢复，不假定尚未初始化或已删除的数据库可用。

## Schema 与权限结论

专属实验确认：`vector` 和 `pg_trgm` 由初始化管理员安装到独立 `extensions` schema 后，测试角色不需要 SUPERUSER/CREATEDB/CREATEROLE，也能执行已有的 `DROP SCHEMA public CASCADE` fixture、Alembic 建表和向量索引迁移。

在三个业务槽范围内，`test_python` 仅能连接 `questionbank`/`questionbank_test`，`test_java` 仅能连接 `questionbank_java_test`；REVOKE PUBLIC CONNECT 后逐槽 fresh connection 验证身份、角色权限、反向连接拒绝。Java 槽仅由 Python Alembic 准备 schema，没有执行 Java 测试或修改 Java 实现。

表 schema 仍全部由 Alembic 管理。`backend/tests/conftest.py` 在已 armed 的隔离上下文中验证预建 test database，不再尝试 CREATE DATABASE；普通测试行为不变。pytest fixture 清空 public 后，仅允许 Python-test 槽同时满足“无 alembic head 且 public 无表”的暂态；其它 schema/head 不符拒绝执行。后续 `upgrade head` 恢复后，三个槽的 `heads`、`check` 都通过。

v2 的 `source_sha256` 是 curated build context 的真实 SHA-256；嵌入 v1 的 `head` 使用全零兼容哨兵，**不是 Git commit，也不能用作已验证的 Git HEAD**。`compose_sha256` 对应该 adapter 的 Dockerfile 字节。这个 adapter 不提供 HTTP /health 身份证明或 parity compare。

## 实际验证

环境变量及入口：

```bash
PY="$(/Users/mac/.local/bin/penv --path)"
export TMPDIR="$PI_SCRATCH_DIR" PYTHONDONTWRITEBYTECODE=1
unset DOCKER_CONTEXT
export DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"
RUNTIME="$PI_SCRATCH_DIR/s1-docker-05"
"$PY" -S -m tools.migration_parity.test_docker_environment create --runtime "$RUNTIME"
# run 支持以下白名单组合（真实验收调用同一 adapter.run 路径）
"$PY" -S -m tools.migration_parity.test_docker_environment run --runtime "$RUNTIME" -- python-test tests/test_api_auth.py tests/test_paper_api.py
"$PY" -S -m tools.migration_parity.test_docker_environment run --runtime "$RUNTIME" -- python-alembic upgrade head
"$PY" -S -m tools.migration_parity.test_docker_environment run --runtime "$RUNTIME" -- python-alembic heads
"$PY" -S -m tools.migration_parity.test_docker_environment run --runtime "$RUNTIME" -- python-alembic check
"$PY" -S -m tools.migration_parity.test_docker_environment run --runtime "$RUNTIME" -- python-lint ruff check app/
"$PY" -S -m tools.migration_parity.test_docker_environment destroy --runtime "$RUNTIME"
```
最终真实 runtime 为 `mathagent-test-c9391fb87daf`，Python image ID 为 `sha256:cf41a0bbfd88c02ba18ba00a7dda497d792bcb7d17e59a40b5136c250a77c3c4`。

| 验证 | 实际结果 |
|---|---|
| `"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v` | exit 0；296 tests，OK（包含 24 个 Docker adapter 安全/生命周期单测） |
| Ruff：Docker adapter/测试、backend/app、conftest、bootstrap、auth/native-settings 拆分文件 | exit 0；All checks passed |
| CLI create | exit 0；独立物理资源读回成功 |
| `"$PY" -S "$PI_SCRATCH_DIR/docker-acceptance.py"` | 最终 exit 0；实际 Docker 正反例及响应丢失恢复全过程 |
| Python auth + paper pytest | 35 passed，0 skipped；零选中测试另测为拒绝，不伪造成功 |
| Alembic upgrade/head/check | 三个槽均为 `0036_question_figure_role`，check 无 schema drift |
| Python container lint | `lint: ok` |
| Redis owner marker 篡改 | run/destroy 的 preflight 均拒绝；fencing 完成后 active 为空，未删除资源 |
| 并发 CLI flock | exit 2，固定安全错误，不泄露参数 |
| 物理 ID、mount、credential digest 篡改 | 执行拒绝，恢复原私有文件后可继续 |
| 真正 network create 后注入响应丢失 | 独立 `mathagent-test-e1572dc7ed04` 经 destroy 恢复，resources_remaining=0 |
| 真正 rm 后注入响应丢失 | pending 保留；再次 destroy 恢复删除，resources_remaining=0 |
| persistent active | run 拒绝；recover 成功 |

原始日志/临时脚本仅在本会话 scratch：`docker-create-05.log`、`docker-acceptance-final.log`、`docker-acceptance.py`、`s1-final-unit.log`、`s1-final-ruff.log`；前轮实验为 `extension-probe.log`、`docker-runs-02-corrected.log`、`docker-acceptance.log`。不在报告保存凭据。

早期输入过错误 pytest 文件名和省略 lint 参数，均被白名单拒绝；改用上述精确参数后通过。最终验证脚本曾因自身变量行编辑错误 NameError（未触发资源操作），修正后整段重跑 exit 0。这些失败不计为测试通过。

## 清理与交付边界

- 所有本轮及前轮专属 test container/network/volume 已清理。最终对 `io.mathagent.test.runtime` label 的三类 Docker inventory 均为空（exit 0），未使用 prune。
- 镜像与构建缓存作为可复用输入保留，**不计入“resources_remaining=0”的 container/network/volume 口径**；私有 runtime manifest/credentials 保留在 scratch 用于审计，数据库已销毁。
- 没有在日常数据库/Redis/storage 上执行测试、迁移、清表或清理；没有修改 Java/parity 实现、没有宿主安装依赖。
- 按项目要求执行主工作树 `./scripts/app-services.sh restart`，exit 0；status 四服务运行；`/api/v1/health` 返回 `{"status":"ok"}`，`/imports` HTTP 200。status 的可选 Git 元数据探测以不调用 Git 的 shell stub 禁用，脚本未修改；未执行日常数据库迁移。
- 未验证 Docker daemon/宿主掉电、恶意同 UID 篡改、损坏 journal 的自动修复；此类情况保持拒绝，不推断安全、不自动接管。目录 flock 是合作进程隔离，不是对 Docker 管理员的安全边界。
- ready runtime 的数据面读回失败仍不提供 force destroy 绕过；须先查明并恢复读回条件，异常资源的人工清理另按物理证据授权。执行授权过期不再单独阻塞 cleanup，但没有取消 destroy 前读回。
- Java executor、Maven/JPA IT、整个 S1-02 以及双实现业务 HTTP/parity 仍不在本次完成口径。

## 必要安全评审 P2 收敛验证

本次仅修复已核实的两项 P2，没有重新启动整轮评审、没有扩展 Java/parity，也没有 Git 操作。

1. **过期与清理资格分离**：原 ready `destroy` 和 worker `settings_values` 都使用执行有效期校验，导致正确归属资源也因过期无法销毁。新增 cleanup-only manifest 校验复用全部结构/值/身份规则，仍要求 `created_at <= now`、`created_at < expires_at`；只不要求 `now < expires_at`。普通 run/bootstrap 仍严格拒绝过期。私有 worker 的固定 `cleanup-preflight` 只接受空参数、检查凭据身份并进行同一套 DB/head/Redis/storage fresh readback，之后立即返回；不导入/初始化 backend settings，不 arm bootstrap，不更新或伪造原时间，不暴露 public run 白名单入口。
2. **原子写入中断恢复**：`recover/destroy` 在持目录锁之后、读取正式文件之前，只丢弃两种已知 `.pending` 临时文件。先核验目录闭合及每个临时文件的属主、0600、常规文件、单硬链接、无符号链接、至多 64 KiB，再 unlink/fsync；未知文件及恶意类型/权限仍拒绝。临时 JSON 无论完整还是半写都不解析、不提升为状态；已提交文件为唯一权威。缺正式 state 不接管资源；已提交 active 必须先成功 fence 才能清除，fence 失败保持 active。

验证统一使用 `PY="$(/Users/mac/.local/bin/penv --path)"`、`TMPDIR="$PI_SCRATCH_DIR"`、`PYTHONDONTWRITEBYTECODE=1`，外层 Python 均带 `-S`。日志均保存在会话 scratch。

| 命令/场景 | 结果与日志 |
|---|---|
| `"$PY" -S -m unittest tools.migration_parity.tests.test_docker_cleanup -v`（实现前） | exit 1，3 tests/3 errors；包含真实 destroy 在原有效期校验处拒绝，`p2-expiry-red.log` |
| 同命令（首项实现后） | exit 0，3 tests，`p2-expiry-green.log` |
| `"$PY" -S -m unittest tools.migration_parity.tests.test_docker_atomic_recovery -v`（实现前） | exit 1，4 tests/12 subtest errors；真实子进程在 fsync 后 rename 前 `_exit(73)` 遗留 state/credentials pending，recover/destroy 均被原额外文件检查挡住，`p2-atomic-red.log` |
| 同命令（第二项实现后） | exit 0，4 tests，`p2-atomic-green.log`；随后补充 fence 失败、持锁及缺正式文件反例 |
| `"$PY" -S "$PI_SCRATCH_DIR/p2-real-verify.py"` | exit 0，`p2-real-verify.log`；专属 runtime `mathagent-test-0509ca4c7db2` |
| 真实 auth/paper 与迁移 | 35 passed/0 skipped；三个槽 upgrade/heads/check 均为 `0036_question_figure_role` |
| 真实过期负例 | 仅在专属验收 fixture 注入合法历史时间（未等待 24h）；run 与 public cleanup runner 拒绝；错误 Redis owner 时过期 destroy 仍拒绝且物理资源保留 |
| 真实中断与 fencing | 两类 pending 分别由真实子进程在 rename 前退出产生；已提交 active + container 内长驻子进程经 recover stop/读回/start 后清除，tmpfs marker 消失 |
| 真实过期销毁 + pending | cleanup preflight 通过，原 contract/时间未改变，7 个精确资源全部销毁；最终 inventory 验证无残留，不 prune |

边界：不自动修复正式 state/credentials 损坏，不对恶意同 UID 提供隔离；Docker daemon/宿主掉电未测。此次真实验证使用新建镜像中的 cleanup worker；没有把旧镜像就地换成新镜像或延长旧环境执行授权。数据面不可达（包括 worker 不可启动）时仍按读回失败拒绝销毁，而不是取消身份检查。镜像/构建缓存与私有 scratch 审计文件保留。

最终增量包含 10 个新测试：cleanup 4 个、原子恢复 6 个。`"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v` 最终 **306 tests，OK，exit 0**（`p2-final-unit.log`）；`backend/.venv/bin/ruff check` 本次四个工具模块与两个新增测试模块 **exit 0**（`p2-final-ruff.log`）。最终三类 test-label inventory 输出为空（`p2-final-inventory.log`）。本次修复没有再次重启日常服务；上文服务重启是前轮记录，不作为本轮新增验证。

## 主代理独立复验

- 独立执行工具全套：306 tests，OK，exit 0；Docker 模块/测试、policy 和完整 backend/app 的 Ruff exit 0。日志为会话 scratch 的 `parent-p2-full.log`。
- 新建独立 runtime `mathagent-test-54aeb1a9bec8`，重跑 35 项真实 auth/paper 测试（零跳过）和三个库槽的 Alembic upgrade/heads/check；过期 run、public cleanup runner、错误 Redis owner 的过期 destroy 均拒绝。
- 两类原子写临时文件分别经真实子进程在 rename 前退出产生；recover 完成容器后代 fencing，随后过期 destroy 成功，原 contract 时间未变，全部精确资源读回不存在。日志为 `parent-p2-real-verify.log`；该独立运行使用新 runtime，不复用实现者的已销毁资源。
- `./backend-java/mvnw -f backend-java/pom.xml -B -ntp verify`：25 tests、零失败/错误/跳过，BUILD SUCCESS；仍只是默认无资源 Java 验证，日志为 `parent-s1-java-verify.log`。
- 修复后主工作树再次执行原 `./scripts/app-services.sh restart` 和 `status`，exit 0；api/worker/beat/web 均运行，健康接口返回 `{"status":"ok"}`，`/imports` HTTP 200。端口检查沿用 scratch 的 lsof 适配器，未修改项目服务脚本。
- 后续尚须接回计划中的统一 CLI 和真实 Git/build 身份，建设 Java Docker/身份探针/JPA 与真实 HTTP IT、parity 接缝；本报告不将这些未实现内容或整个 S1-02 标记完成。
