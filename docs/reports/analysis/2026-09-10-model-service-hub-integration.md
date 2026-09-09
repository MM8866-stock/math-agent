# 模型服务中心集成记录

## 范围与隔离

用户已授权修复 A1/A2、接管 A3，并继续 A4-A10。集成分支为
`codex/model-service-hub-integration`，起点为 `a007cd1`。
原 A3/A4 worktree 的在制内容保留，不以未提交修改认定完成。

仅使用隔离 PostgreSQL `127.0.0.1:65260`，fixture 白名单为
`questionbank_test` 与 `questionbank_model_hub_migration_test`，串行运行。
没有迁移开发或生产数据库、调用收费模型、推送或部署。

## A1/A2 首批评审修复

- 用途 disabled 阻止新导入冻结和旧快照出站；每次 embedding 重试前重新检查主库。
- 新导入固定 binding 指定的 revision，不追随可变 provider.version。
- 已撤销 revision 不再解析为可用凭据；测试 binding 使用固定 revision。
- HTTP 激活接受完整 CAS 字段，stale 返回 409；幂等结果与激活状态同事务持久化。
- 引用检查刷新数据库状态，拒绝其他事务已经释放但 Session 中仍缓存的引用。
- 保留旧 URL 和旧 version 激活兼容入口；修正原测试中缺失控制行/双指针不一致的建模。

RED：五项缺陷在原集成基线上均复现失败。
GREEN（2026-09-10）：以下命令 258 passed，无跳过；ruff 与 diff check 通过。

```sh
.venv/bin/python -m pytest tests/test_model_hub_gate_contracts.py tests/test_model_control_migration.py tests/test_model_purpose_controls.py tests/test_runtime_model_config.py tests/test_import_embedding_snapshot.py tests/test_embedding_repository.py tests/test_embedding_rebuild.py tests/test_settings_api.py tests/test_embedding_client.py -q --tb=short
.venv/bin/ruff check app/ tests/test_model_hub_gate_contracts.py
git diff --check
```

以上为修复批次证据，不是 A1-A10 联合验收。后续仍需核查 A1 DTO/测试证据、
A2 引用所有权和分批清理，以及 A3 实际发布入口、outbox 与后续底座任务。

## A1 DTO 与测试证据补齐

首批修复提交：`cc313bb`。
用途列表新增权威 `mode/generation`，绑定暴露固定 `provider_revision_id`。
成功探针记录包含固定 revision 与无秘密配置摘要；激活和重建创建均验证摘要。
缺少证据或测试后配置发生变化返回 409，不能凭 ready 状态直接放行。

RED：新增 3 项用例分别复现 DTO 缺失与两类无效证据启用。
GREEN：以下命令 203 passed；ruff 通过。

```sh
.venv/bin/python -m pytest tests/test_model_hub_gate_contracts.py tests/test_model_purpose_controls.py tests/test_settings_api.py tests/test_embedding_rebuild.py tests/test_runtime_model_config.py -q --tb=short
.venv/bin/ruff check app/ tests/model_hub_support.py tests/test_model_hub_gate_contracts.py
```

## A2 引用与清理修复

A1 DTO/证据提交：`5e3ec4e`。
导入 worker 冻结引用令牌，在每次实际出站、写回及失败状态写入时核验；
旧执行者不能读取新令牌后冒充当前执行者。取消、重试、dispatcher 与 embedding
阶段先锁用途和绑定再锁任务。持久 owner 必须存在，且绑定和 revision 与其快照匹配；
释放操作刷新并锁定引用，已释放的历史引用不允许复活。

清理数据库函数每批最多删除 1000 行，编排层逐批提交；真实 1500 行崩溃用例
确认首批提交后保持 cleaning/剩余 500，恢复只删剩余行，重复执行返回 0。
相似题入口使用控制行准入，60 秒引用租约、45 秒总 deadline，过期结果不返回。

RED：5 项引用/清理缺陷、2 项检索入口缺陷、2 项旧 worker 继续发送/覆盖状态缺陷已分别复现。
GREEN：2026-09-10 以下串行集成命令 133 passed，无 skip；ruff/diff check 通过。

```sh
.venv/bin/python -m pytest tests/test_binding_reference_fencing.py tests/test_binding_references.py tests/test_reference_entrypoints.py tests/test_model_hub_gate_contracts.py tests/test_import_embedding_snapshot.py tests/test_embedding_repository.py tests/test_embedding_rebuild.py tests/test_question_embedding_refresh.py tests/test_import_control_api.py tests/test_import_job_pipeline.py tests/test_question_api.py -q --tb=short
.venv/bin/ruff check app/ tests/test_binding_reference_fencing.py tests/test_reference_entrypoints.py
```

后续整合重点仍是 A3：后台刷新当前仍持题目锁调用 embed、正式发布尚未消费新协议，
以及编辑/删除/重处理的全入口锁顺序；不以本批通过认定这些路径已完成。
