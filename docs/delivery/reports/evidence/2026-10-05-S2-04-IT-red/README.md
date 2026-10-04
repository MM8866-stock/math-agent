# S2-04 红灯证据（CandidateReviewIT）

- **日期**：2026-10-05。**用途**：证明 `CandidateReviewIT` 的断言依赖真实的候选写入口，不是空跑。
- **做法**：在候选写入口与 SecurityConfig 的写方法放行都**尚未实现**时，直接在隔离 runtime 内跑同一条 IT 命令。
- **命令**：`test_environment run --runtime <隔离 runtime> -- java-test -Ppostgres-it -Dit.test=CandidateReviewIT verify`
- **结果**：**8 项 / 8 失败 / 0 错误 / 0 跳过**，全部返回 403 `ACCESS_DENIED`
  （`SecurityConfig` 当时只对 `/api/v1/question-candidates/**` 放行 GET，PATCH/POST 一律拒绝），
  即失败来自「写入口不存在」，不是夹具或环境问题。

原始报告见同目录 `TEST-*.xml` 与 `failsafe-summary.xml`。
**本目录不是绿灯证据。**
