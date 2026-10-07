# 人工批准基线

顶层 10 份 JSON 是在 `0035_region_pipeline` 上录制并获人工批准的 Python HTTP 历史基线，覆盖 `python-smoke-v1`。用户在 PI-Desktop 会话 `73950a4f-e669-458d-96b9-ac50a070532c` 批准了候选及 `B-paper-edit-001` 的 `$.updated_at` 规则；审批记录时间 `2026-09-29T11:03:56.051111+00:00`。`0036_question_figure_role` 的另一次批准和基线保存在[版本目录](0036_question_figure_role/README.md)，不覆盖顶层文件。

**目录现状（2026-10-08 核对）**：本目录共 61 份已批准 JSON，按 `fingerprints.schema_heads` 分三档——`0035_region_pipeline` 10 份（顶层 `python-smoke-v1`）、`0036_question_figure_role` 14 份、`0037_model_usage_cost` 37 份。其中 `0037` 那 37 份是 `a35a606c`（2026-10-07）按用户「过期了就用最新的」指示发布的 7 个 scope 重录基线（`stage2-query-v1` 9、`stage1-read-v1` 3、`stage2-edit-v1` 4、`stage2-review-read-v1` 17、`stage2-review-quarantine-v1` 1、`stage2-review-unbound-v1` 1、`stage1-rpc-v3` 2），相对旧已发布版本，部分基线的 schema 指纹由 `0036` 变为 `0037`，4 份 `stage2-edit-v1` 的 `$.updated_at` 也随重录变化；不能概括为只改审批字段或响应体未变。既有 case 的 `case_sha256` 保持不变，新 RPC v3 使用对应新修订。`stage1-rpc-v1/v2`（各 2 份，`0036`）的期望已过期（`$.total` 2 对实际 3），**保留为历史、由 `stage1-rpc-v3` 取代，不再发布**。

**「已发布」不等于「按现行版本 compare 通过」**：这 37 份钉在 `0037_model_usage_cost`，而仓库现行 Alembic head 已是 `0038_import_batch_items`；`fingerprints` 逐字段严格比对且与 target 无关，所以这批基线对现行 head 会再次过期，`compare` 仍未在任何一侧跑通。若要让 compare 通过，须按既有规则重录候选并**重新人工批准**，不得由执行者自行批准；本轮不重录、不自行批准。此前「候选仍在 scratch、等待首次人工批准」的说法到此为止，候选已发布，但版本漂移问题仍未解决。

- `record` 只能写入一个尚不存在的候选目录，不能向 `approved` 目录（含路径祖先）写入，不能覆盖既有候选。
- `compare` 只接受 `state="approved"`、具有非空 `approval.reference` 和合法带时区 `approval.reviewed_at` 的 bundle。它只校验结构，不能证明审批真实性。
- `selfcheck` 可读取 candidate，但只允许同侧 target，并核对用例、规则与环境指纹。
- CLI 不提供自动接受差异或自动批准命令。上面各批历史审批有各自范围；从重录候选发布与相对旧基线的变化是两件事，不能把审批字段变更概括成所有重录内容未变。后续新基线仍须按原规则审阅，本轮未重录或修改 JSON。
- bundle 文件名固定为 `<case_id>.json`；更多格式、命令与限制见[工具说明](../../README.md)。

顶层 `0035` 基线于 2026-09-29 隔离 compare：9 PASS、1 PASS_WITH_EXCEPTION，0 DIFF／ERROR／SKIP／INCONCLUSIVE，退出码 0；`0036` 的独立 compare 证据见[版本目录](0036_question_figure_role/README.md)。两者都仅代表 Python 范围，`claims_full_dual=false`。
## stage1-read-v1（2026-10-03 人工批准）

`stage1-read-v1/` 是 `0036_question_figure_role` 与 `papers-read-v2` fixture 上录制的三份 Python HTTP 候选，覆盖健康、试卷列表与试卷详情三个只读入口，scope 仅 `targets=["python"]`、`claims_full_dual=false`。用户在 PI-Desktop 会话 `73950a4f-e669-458d-96b9-ac50a070532c` 通过 asktool 明确批准，审批时间 `2026-10-03T04:07:44.584109+00:00`。

- 发布时逐份核对：与原候选相比只改变 `state` 与 `approval`，响应、规则与指纹未变；顶层 0035 十份与 `0036_question_figure_role/` 未被覆盖。
- 批准范围仅三份正常 200 响应，无忽略字段或时间宽松规则。分页、字面过滤与错误分支只有真 HTTP IT 证据，不据此推断另有批准基线。
- `compare` 证据：Python scope compare 3 PASS；Java 逐 case compare 3 PASS、0 DIFF/ERROR/INCONCLUSIVE/SKIP。详见[验收报告](../../../../docs/delivery/reports/2026-10-03-S1-03只读试卷查询与stage1-read-v1批准对比验证.md)。

## stage1-rpc-v1（2026-10-04 人工批准）

`stage1-rpc-v1/` 是 `0036_question_figure_role` 与 `stage1-rpc-v1` fixture 上录制的两份 Python HTTP 候选，覆盖 `GET /api/v1/imports` 与 `GET /api/v1/imports/{job_id}` 两个只读入口，scope 仅 `targets=["python"]`、`claims_full_dual=false`。用户在 PI-Desktop 会话 `73950a4f-e669-458d-96b9-ac50a070532c` 经 asktool 明确批准（原文：“批准这两份候选，继续 Java compare 和后续任务”），审批时间 `2026-10-03T18:12:12.903787+00:00`。

- 发布时逐份核对：与原候选相比只改变 `state` 与 `approval`；响应、规则与指纹未变。`stage1-read-v1`、`0036_question_figure_role/` 与顶层 0035 十份均未被覆盖。
- 批准范围仅两份正常 200 响应，无忽略字段、无数值容差、无时间宽松路径（仅比较 `content-type`）。404/401、故障映射与零业务写只有真 IT 证据，不据此推断另有批准基线。
- `compare` 证据：Python scope compare `PASS:2`（0 DIFF/ERROR/INCONCLUSIVE/SKIP）；Java 逐 case compare `R-import-list-001`、`R-import-detail-001` 均 `status=PASS`、`issue_count=0`。详见[验收报告](../../../../docs/delivery/reports/2026-10-04-S1-05只读R真实链路与失败映射验证.md)。

## stage1-rpc-v2（2026-10-04 人工批准，取代 v1 作为当前修订）

用户提交 `f1f6d467` 给导入任务响应新增 `recognition_evaluation`，与冻结契约冲突；用户选择把它纳入契约（proto `optional bool recognition_evaluation = 20`，含 presence），因此需要新修订。`stage1-rpc-v2/` 是同一 fixture（`stage1-rpc-v1`）与同两个 case 上重新录制的 Python HTTP 候选，仅比 v1 多三处期望字段（`$.items[*].recognition_evaluation`、`$.recognition_evaluation`，实测均为 `false`），其余逐字节相同；用户在 PI-Desktop 会话 `73950a4f-e669-458d-96b9-ac50a070532c` 经 asktool 明确批准，审批时间 `2026-10-03T23:40:23.746360+00:00`。

- `stage1-rpc-v1/` 两份**原样保留为历史**（未删未改），仅对 v2 做当前 compare；scope 仍 `targets=["python"]`、`claims_full_dual=false`。
- 批准范围仅两份正常 200 响应，无忽略字段、无数值容差、无时间宽松路径；`recognition_evaluation=true` 的 presence 语义由黄金字节与 `rpc-tests` 的 29 项 IT 覆盖，不在基线响应内。
- `compare` 证据：Python scope compare `PASS:2`（0 DIFF/ERROR/INCONCLUSIVE/SKIP）；Java 逐 case compare 两份 `status=PASS`、`issue_count=0`。详见[验收报告](../../../../docs/delivery/reports/2026-10-04-S1-05b-导入RPC契约新增字段与stage1-rpc-v2验证.md)。
- **后续注记（2026-10-08）**：`stage1-rpc-v2` 的期望此后过期（`$.total` 2 对实际 3），`a35a606c` 未再发布 v2，改以 `stage1-rpc-v3` 取代；上面那份 `0036` 时期的 Java compare 证据是历史，不代表当前 HEAD 通过。

## stage2-review-read-v1 / stage2-review-quarantine-v1 / stage2-review-unbound-v1（2026-10-05 人工批准）

三份目录分别是 `stage2-review-read-v1`（17 case）、`stage2-review-quarantine-v1`（1 case）、`stage2-review-unbound-v1`（1 case）在三个绑定前态夹具集上录制的 Python HTTP 候选，覆盖 `GET /reviews`、`GET /question-candidates/{id}/review-context`、`GET /questions/{id}/duplicate-candidates`、`GET /questions/{id}/similar` 四个只读能力（`reviews-01`、`reviews-03`、`questions-06`、`questions-07`）；scope 仍 `targets=["python"]`、`claims_full_dual=false`。用户在 PI-Desktop 会话 `1a044eed-2f4a-40b1-8296-7f86dc31dd45` 经 asktool 明确批准（原文：“批准全部 19 份，并继续 compare”），审批时间 `2026-10-04T17:15:58.195143+00:00`。

- 发布时逐份程序化核对：相对原候选**只改变** `state` 与 `approval`，响应、规则与指纹未变；既有 `0035`、`0036_question_figure_role`、`stage1-read-v1`／`stage1-rpc-v1`／`stage1-rpc-v2`、`stage2-query-v1` 均未被覆盖。
- 批准范围 19 份全部使用默认比较规则（仅比较 `content-type`），无忽略字段、无数值容差、无时间宽松路径。
- `compare` 证据：Python scope compare 17＋1＋1 全 PASS（0 DIFF/ERROR/INCONCLUSIVE/SKIP）；Java 逐 case compare 17＋1＋1 全 `status=PASS`、`issue_count=0`，报告绑定 `jar_sha256=0c5449cefb99…`／`source_sha256=692254168043…` 与 schema head `0037_model_usage_cost`。S2-03 落定后又在当前字节上复跑 Java 侧：三份 scope 17＋1＋1 仍全 `status=PASS`／`issue_count=0`，`source_sha256=7f08193cc748…`；`jar_sha256` 逐次构建不同（JAR 条目时间戳不可复现，已核实两次构建的条目名摘要一致）。详见[验收报告](../../../../docs/delivery/reports/2026-10-05-S2-02-05审核读取流程对照与批准基线验证.md)。

## stage2-edit-v1（2026-10-05）

- 批准范围 4 份（`B-paper-edit-001`、`B-question-edit-001`、`B-question-edit-figures-001`、`B-question-edit-null-001`），均为 Python target、`claims_full_dual=false`。
- 唯一非默认比较规则是已审阅的 `$.updated_at` 动态时间例外（随基线一同审阅）。
- record 与 selfcheck 均 0 DIFF/ERROR（4 PASS_WITH_EXCEPTION）；人工批准后 compare 同样 0 DIFF/ERROR。
- 发布时逐份程序化核对：相对原候选只改变 `state` 与 `approval`，响应、规则与指纹未变；既有 `0035`、`0036_question_figure_role`、`stage1-*`、`stage2-query-v1`、`stage2-review-*` 均未被覆盖。
