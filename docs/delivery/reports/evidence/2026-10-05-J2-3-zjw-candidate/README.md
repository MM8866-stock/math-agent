# J2-3 组卷网候选写路径证据

**隔离 runtime**：`mathagent-test-676e12041c18`（已 `destroy`，零残留）　**夹具**：`stage2-zjw-review-v1`

```
ZjwCandidateReviewIT: Tests run: 4, Failures: 0, Errors: 0, Skipped: 0
CandidateReviewIT:    Tests run: 8, Failures: 0, Errors: 0, Skipped: 0   ← MinerU 回归
```

四例覆盖组卷网候选的人工内容确认、驳回、人工重复关联与批准；后一条是**回归**：把四处写路径
gate 从 `isMineruCandidate` 换成新增的 `isMineruRegionCandidate` 后，MinerU 候选仍须被拒。

## 改动

新增 `ReviewVisibility.isMineruRegionCandidate`：只认 `mineru-region-v1` 与
`two-human-gates-v1` 策略，**不再把组卷网逐题一并拒掉**。`isMineruCandidate` 保留给读侧可见性
判定（它仍应把两类都算作需授权材料）。`CandidateReviewService` 的四处 gate 改用前者，
错误消息相应改为「MinerU region …」。

## 取灯过程中修掉的夹具缺陷（非业务红灯）

1. 两个 `zjw_question_image` 产物版本号都是 `1` → 撞 `(job, type, version)` 唯一约束。
2. 候选缺 `content_fingerprint`（非空列）。
3. readback 误用 SQLAlchemy 的 `:key` 写法（psycopg2 要 `%(key)s`）。
4. 四个候选都是 `source_order=1` → 撞 `uq_question_candidates_job_source_order`。
5. 四个用例共用一个候选 → 先跑的改掉状态、后跑的失败；改为各配一个候选。

## 一处值得记的排查弯路

中途出现「容器内 maven 在跑测试前就失败、JUnit 报告根本不产出」的假象 —— 实际是**种子**在
`CANDIDATE_INSERT` 就抛了。worker 把容器侧 traceback 吞成 `TEST_JAVA_WORKER_REFUSED`，我是把
包装脚本注入 java 容器、traceback 打到 **stdout** 才看到的（打到 stderr 会被 `Docker.call` 丢弃，
而 `test_env_io.directory` 的 except 又会把它重写成 `TEST_ENV_IO`）。

另有一处**自相矛盾**的失败：approve 报 422「Candidate is not awaiting review」，但查库发现该候选
恰恰是 `approved`。真因是我的断言写错了 —— `approve` 返回的是**扁平的正式题 DTO**，不是
`{candidate: …}` 包装，所以 `body.candidate.id` 为空。业务本身是成功的。
