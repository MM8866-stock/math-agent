# S2-07 QuestionDeletionIT 红灯证据

本目录记录 S2-07「正式题删除」切片取红灯与取绿灯的原始输出。所有命令均在独占的隔离
runtime（`backend-tests` profile）内运行，未接触日常数据面。

## 红灯 1：Hibernate 命名参数后接 `::` 强转（已修）

**前态**：`QuestionEditQueries.clearDuplicateReferences` 的 SQL 写成
`jsonb_build_object('deleted_question_id', :questionId::text)`。

**复现方式**：`test_environment run -- java-test -Ppostgres-it -Dit.test=QuestionDeletionIT verify`。
runner 在红灯时按设计以 `TEST_DOCKER_COMMAND` 拒绝（`reports()` 要求 `code == 0`），
stderr 只给出固定码；下列输出由同一隔离 runtime 内、同一条 maven 命令的原始日志取得。

maven 结果：

```
[INFO] Running com.mathagent.backend.application.QuestionDeletionIT
[ERROR] Tests run: 3, Failures: 1, Errors: 0, Skipped: 0, Time elapsed: 2.662 s <<< FAILURE! -- in com.mathagent.backend.application.QuestionDeletionIT
[ERROR] com.mathagent.backend.application.QuestionDeletionIT.deleteDetachesEveryPaperAndRemovesTheQuestion -- Time elapsed: 2.237 s <<< FAILURE!
org.opentest4j.AssertionFailedError: {"error":{"code":"INTERNAL_ERROR","message":"Internal server error","request_id":null}} ==> expected: <200> but was: <500>
	at com.mathagent.backend.application.QuestionDeletionIT.delete(QuestionDeletionIT.java:83)
	at com.mathagent.backend.application.QuestionDeletionIT.deleteDetachesEveryPaperAndRemovesTheQuestion(QuestionDeletionIT.java:42)
[INFO] Results:
[ERROR] Tests run: 3, Failures: 1, Errors: 0, Skipped: 0
```

`ApiErrors#unexpected` 按设计不写日志，因此以 `--logging.level.org.springframework.web=DEBUG`
启动同一镜像里的应用后重发 `DELETE /api/v1/questions/<Q1>`，取得真实异常：

```
.m.m.a.ExceptionHandlerExceptionResolver : Using @ExceptionHandler com.mathagent.backend.api.ApiErrors#unexpected(Exception)
.m.m.a.ExceptionHandlerExceptionResolver : Resolved [org.springframework.dao.InvalidDataAccessResourceUsageException: No argument for named parameter ':questionId::text']
o.s.web.servlet.DispatcherServlet        : Completed 500 INTERNAL_SERVER_ERROR
```

**根因**：Hibernate 把 `:questionId::text` 整体当作一个命名参数名，`setParameter("questionId", …)`
自然绑不上。同一仓库其余原生 SQL 一律用 `CAST(:x AS type)`，只有这一处例外。

**修复**：改为 `CAST(:questionId AS text)`（`QuestionEditQueries.java`）。

以 `test_java_app` 身份对隔离库逐条执行该切片的全部语句（事务内 `ROLLBACK`）确认 SQL 与授权本身无误，
六条语句全部成功，说明缺陷只在 Hibernate 的参数解析层。

## 红灯 2：`QuestionDeletionIT` 三个用例互相依赖（已修）

修掉上面的 500 后，同一命令转为 2 项失败 —— 删除用例先执行并真的删掉了 Q1，另外两个用例
仍按「Q1 还在」写断言。原始 failsafe 报告见 `s207-red-2-ordering-failsafe.txt`：

```
Tests run: 3, Failures: 2, Errors: 0, Skipped: 0, Time elapsed: 2.992 s <<< FAILURE!
  deleteMissingQuestionIs404            -- expected: <0> but was: <1>   (audits 绝对计数)
  deleteRequiresAdminAndChangesNothing  -- expected: <1> but was: <0>   (Q1 已被删除用例删掉)
```

**修复**：权限用例改用夹具里不参与任何试卷关联的 Q2；三处审计与关联断言全部改成相对计数。

## 绿灯

`run -- java-test -Ppostgres-it -Dit.test=QuestionDeletionIT verify` 退出码 0，完整工具输出见
`s207-green-run.json`：

```
tests 3  failures 0  errors 0  skipped 0
suites {'com.mathagent.backend.application.QuestionDeletionIT': {'errors': 0, 'failures': 0, 'skipped': 0, 'tests': 3}}
log_scan {'clean': True, 'files': 2, 'hits': {'bearer_header': 0, 'jwt_secret': 0, 'jwt_token': 0, 'password': 0}}
```

JUnit XML 由 worker 的只读副本（`/tmp/java-it-reports`，在 `_quiesce` 重置 tmpfs 之前）取出：
`s207-green-failsafe.xml`、`s207-green-failsafe.txt`、`s207-green-failsafe-summary.xml`。

## 运行记录

| 项 | 值 |
| --- | --- |
| 隔离 runtime | `mathagent-test-5aa683b3fae1`（`backend-tests` profile，运行后已 `destroy`） |
| build_sha | `c211346236c403b7b40e6b5bff773dc2e49febd0` |
| jar_sha256 | `4b3e1c489e3dd888dd0e7f5a99860c8b7ce1fcd67d359c9fef96a6405ea34477` |
| schema head | `0037_model_usage_cost` |
| 夹具 | `questions-v1` |
