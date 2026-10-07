# `0036_question_figure_role` Python 基线

本目录保存 `python-smoke-v1` 的 10 份独立版本基线。用户在 PI-Desktop 会话 `73950a4f-e669-458d-96b9-ac50a070532c` 明确批准逐份审阅过的 `parity-0036-record/candidates/`，并授权发布、重建隔离环境、执行 compare、销毁和更新记录。`B-paper-edit-001` 仅沿用已审阅的 `$.updated_at` 动态时间规则。

顶层 `../*.json` 是 `0035_region_pipeline` 的历史 approved 基线，保持原样。compare 时必须显式使用本目录作为 `--baseline`；不能把 `0035` 的结果写成 `0036` 的验收。结果与证据见[阶段 0 版本与 JPA 隔离验证记录](../../../../../docs/delivery/reports/2026-09-29-阶段0版本与JPA隔离验证记录.md)。

本批审批记录时间 `2026-09-29T12:56:22.878695+00:00`。在专属 Compose project `mathagent-parity-c21aa631c466`、environment `1033026405c6ebdcc716df5d` 中执行 `run_suite.sh compare --scope python-smoke-v1 --baseline tools/migration_parity/recordings/approved/0036_question_figure_role`，退出码 0：9 PASS、1 PASS_WITH_EXCEPTION、0 DIFF／ERROR／SKIP／INCONCLUSIVE；10 份报告均绑定 `0036` head、issue_count=0、`claims_full_dual=false`。随后 `destroy`；无残留容器、网络、卷及 18000 监听。原始汇总和日志位于会话 scratch 的 `parity-0036-approved-compare/` 与 `parity-0036-approved-compare.log`。
