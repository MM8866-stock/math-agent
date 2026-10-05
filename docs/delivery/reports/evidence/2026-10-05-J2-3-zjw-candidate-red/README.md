# J2-3 组卷网候选写路径红灯证据

**隔离 runtime**：`mathagent-test-943b34dc5b98`（已 `destroy`，零残留）　**夹具**：`stage2-zjw-review-v1`

`run -- java-test -Ppostgres-it -Dit.test=ZjwCandidateReviewIT verify` 被 runner 按设计拒绝
（`reports()` 要求 `code == 0`）；JUnit XML 由 worker 复制到容器 `/tmp/java-it-reports`，在
`_quiesce` 重置 tmpfs 之前取出。

```
Tests run: 4, Failures: 4, Errors: 0, Skipped: 0
  zjwCandidateCanBeEdited          expected: <200> but was: <422>
  zjwCandidateCanBeRejected        expected: <200> but was: <422>
  zjwCandidateCanBeLinkedToADuplicate  expected: <200> but was: <422>
  zjwCandidateCanBeApproved        expected: <200> but was: <422>
```

四条响应体分别是：

```
DRAFT_NOT_PUBLISHABLE / "MinerU candidate editing is not implemented in this slice"
DRAFT_NOT_PUBLISHABLE / "MinerU candidate rejection is not implemented in this slice"
DRAFT_NOT_PUBLISHABLE / "MinerU duplicate linking is not implemented in this slice"
DRAFT_NOT_PUBLISHABLE / "MinerU candidate approval is not implemented in this slice"
```

这正是 J2-1 静态盘点指出的那四处 gate（`CandidateReviewService` 的 70/146/173/228 行），现在由真实
IT 证实：它们用同一个 `ReviewVisibility.isMineruCandidate` 判定，**同时挡住 MinerU 与组卷网**。

## 夹具侧取灯时修掉的三处（都不是业务红灯）

1. 两个 `zjw_question_image` 产物版本号都是 `1`，撞 `(import_job_id, artifact_type,
   artifact_version)` 唯一约束 → 按片段序号区分。
2. 候选缺 `content_fingerprint`（非空列）。
3. readback 的 SQL 误用 `:key`（那是 SQLAlchemy 的写法），psycopg2 需要 `%(key)s`。

## 下一步

把四处 gate 从「MinerU 或组卷网一律拒绝」改为「只拒绝 MinerU」，组卷网候选走 Python
`review.py`/`publishing.py` 的 zjw 分支。MinerU 候选维持拒绝（那部分确实未做且不在本期范围）——
现有 `CandidateReviewIT` 的 MinerU 用例（0102 等）就是它的回归保护。
