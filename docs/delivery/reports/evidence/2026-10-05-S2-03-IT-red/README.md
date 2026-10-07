# S2-03 红灯证据（QuestionEditIT）

- **日期**：2026-10-05。**用途**：证明 `QuestionEditIT` 的断言依赖真实的写入行为，不是空跑。
- **做法**：在 `QuestionEditService.update` 开头临时插入「只回读当前详情、不做任何写入」的探针
  （`RED_PROBE = true`），其余源码与绿灯时完全一致；随后在隔离 runtime 内跑同一条命令。
- **命令**：`test_environment run --runtime <隔离 runtime> -- java-test -Ppostgres-it -Dit.test=QuestionEditIT verify`
- **结果**：8 项中 7 项失败，全部是业务断言失败，不是配置或工具错误：

| 用例 | 红灯表现 |
|---|---|
| `patchStemTextRecomputesFingerprintAndDeletesEmbedding` | 题干仍是原值（写入未发生） |
| `patchWithoutFieldChangesKeepsAuditChangesNull` | `version` 仍是 1，不是 2 |
| `patchExplicitNullClearsFieldWhileOmittedFieldStaysUnchanged` | `answer_text` 未被清空 |
| `patchFiguresRoleOnlyKeepsEmbeddingRow` | `version` 仍是 1，不是 2 |
| `staleVersionIsRejectedWithoutSideEffects` | 返回 200，不是 409 |
| `invalidQuestionTypeIsRejected` | 返回 200，不是 400 |
| `choiceWithoutOptionsIsRejected` | 返回 200，不是 400 |

`missingQuestionIs404` 在红灯下仍通过：探针仍会走详情读取，不存在的题目照旧 404。

原始报告见同目录 `TEST-com.mathagent.backend.application.QuestionEditIT.xml` 与 `failsafe-summary.xml`。
**本目录不是绿灯证据**；绿灯证据见 `../2026-10-05-S2-03-IT-failsafe/`。
