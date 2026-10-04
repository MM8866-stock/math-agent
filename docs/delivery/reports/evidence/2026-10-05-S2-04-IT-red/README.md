# S2-04 红灯证据（CandidateReviewIT）

- **日期**：2026-10-05。
- **红灯（实现前）**：8 项 / 8 失败 / 0 错误，全部 403 `ACCESS_DENIED` ——
  `SecurityConfig` 当时只对 `/api/v1/question-candidates/**` 放行 GET，写方法一律拒绝，
  失败来自「写入口不存在」，不是夹具或环境问题。
- **绿灯（legacy 路径实现后）**：8 项 / **1 失败** / 0 错误 —— 7 项通过。
  剩余 1 项是批准路径的 500，待定位（服务端日志的最后一次记录显示唯一约束冲突
  `uq_paper_questions_paper_source_order`，已补「复用已有关系行 / 判 DUPLICATE_PUBLISH」
  分支后仍未转绿，需要再取一次服务端异常）。

原始报告见同目录 `TEST-*.xml` 与 `failsafe-summary.xml`（当前为最近一次运行的结果）。
