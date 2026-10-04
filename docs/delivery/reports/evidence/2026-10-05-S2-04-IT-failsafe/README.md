# S2-04 绿灯证据（CandidateReviewIT）

- **日期**：2026-10-05。**用途**：legacy 路径实现的隔离绿灯证据。
- **命令**：`test_environment run --runtime <隔离 runtime> -- java-test -Ppostgres-it -Dit.test=CandidateReviewIT verify`
- **结果**：**8 项 / 0 失败 / 0 错误 / 0 跳过**，`log_scan` 干净。
- 同一切片的红灯（实现前 8/8 失败、全部 403 `ACCESS_DENIED`）见
  `../2026-10-05-S2-04-IT-red/`。

原始报告见同目录 `TEST-*.xml` 与 `failsafe-summary.xml`。
