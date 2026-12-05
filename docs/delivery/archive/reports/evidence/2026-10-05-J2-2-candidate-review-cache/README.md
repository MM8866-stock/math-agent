# J2-2 候选审核响应投影陈旧缺陷修复证据

**隔离 runtime**：`mathagent-test-8d7f46d2f26d`（已 `destroy`，零残留）

## 缺陷

`CandidateReviewIT.rejectRecordsReason` 失败，响应体里的 `status` 是**改前的值**（先表现为 `duplicate`，
把 link-duplicate 换走后表现为 `review_required`）。数据库侧未必错，错的是**响应投影**。

## 根因

- `CandidateReviewQueries.markReviewed` 用**原生 UPDATE** 改状态（`CandidateReviewQueries.java:85-94`），
  绕过持久化上下文；
- `ReviewQueries.candidate` 用 `em.find`（`ReviewQueries.java:162-164`），会命中一级缓存；
- 写路径先经 `candidate_for_mutation` 把该行读进上下文，原生 UPDATE 之后 `candidateDetail` 再 `em.find`
  读回的就是**缓存里的旧实体**。

`patch` 路径（`applyUpdate` 原生写后读回）同一形态。

## 修复

新增 `ReviewQueries.freshCandidate`：先 `em.clear()` 再 `em.find`；`ReviewQueryService.candidateDetail`
改用它。只动读回路径，不动写入语义。

## 复测

```
CandidateReviewIT: Tests run: 8, Failures: 0, Errors: 0, Skipped: 0   （修复前 1 失败）
BatchReviewIT:     Tests run: 5, Failures: 0, Errors: 0, Skipped: 0   （共用同一批执行体，一并复测）
```

`BatchReviewIT` 必须单独跑：它与 `CandidateReviewIT` 共用 `stage2-review-write-v1` 夹具**且共用同一个
`LEGACY` 候选**，合跑会互相改状态。这与缺陷本身无关，是测试选择问题。

## 遗留

`CandidateReviewIT` 里 `linkDuplicateMarksCandidate` 与 `rejectRecordsReason` 仍共用 `LEGACY`。修复后
两者不再互相影响（读回已刷新），但**共享可变夹具状态**这个隐患仍在：新增用例时容易再踩。
建议后续给其中一个换独立候选，本轮未做。
