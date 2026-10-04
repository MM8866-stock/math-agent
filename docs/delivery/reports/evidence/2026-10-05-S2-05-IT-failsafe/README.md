# S2-05 绿灯证据（BatchReviewIT）

- **日期**：2026-10-05。**用途**：批量审核全批原子性的隔离绿灯证据。
- **命令**：`test_environment run --runtime <隔离 runtime> -- java-test -Ppostgres-it -Dit.test=BatchReviewIT verify`
- **结果**：**5 项 / 0 失败 / 0 错误 / 0 跳过**，`log_scan` 干净。
- 覆盖：第二项陈旧 → 整批 409 且第一项版本/状态/审计零变更；重复 id → 400；普通用户 delete → 403；
  reject 全批成功 → `{action, processed}`；发布阶段冲突（`DUPLICATE_PUBLISH`）→ 整批回滚且无新正式题。

原始报告见同目录 `TEST-*.xml` 与 `failsafe-summary.xml`。
