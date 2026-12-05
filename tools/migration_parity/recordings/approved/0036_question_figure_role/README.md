# `0036_question_figure_role` Python 基线

本目录保存 `python-smoke-v1` 的 10 份独立版本基线，`fingerprints.schema_heads` 均为
`0036_question_figure_role`。用户在 PI-Desktop 会话 `73950a4f-e669-458d-96b9-ac50a070532c`
明确批准逐份审阅过的 `parity-0036-record/candidates/`，并授权发布、重建隔离环境、执行
compare、销毁和更新记录；审批记录时间 `2026-09-29T12:56:22.878695+00:00`。
`B-paper-edit-001` 仅沿用已审阅的 `$.updated_at` 动态时间规则。

顶层 `../*.json` 是 `0035_region_pipeline` 的历史 approved 基线，保持原样。compare 时必须
显式使用本目录作为 `--baseline`；不能把 `0035` 的结果写成 `0036` 的验收。当时的隔离 compare
为 9 PASS、1 PASS_WITH_EXCEPTION、0 DIFF／ERROR／SKIP／INCONCLUSIVE，退出码 0，
`claims_full_dual=false`；本轮与后续 Java 侧及 V6 隔离矩阵的现行结论统一见
[现阶段收尾与隔离验收](../../../../../docs/delivery/archive/reports/2026-10-08-Java现阶段收尾与隔离验收.md)，
不在此重复过程计数。
