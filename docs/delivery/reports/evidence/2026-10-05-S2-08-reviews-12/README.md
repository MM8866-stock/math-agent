# S2-08 reviews-12 候选配图读取证据

本目录记录 S2-08 第三个纵向切片（`GET /api/v1/question-candidates/{id}/figures/{artifact_id}`）的红灯与绿灯
原始输出。所有命令都在独占的隔离 runtime（`backend-tests` profile）内运行，未接触日常数据面。

## 夹具扩展

在 `stage2-assets-v1` 上追加：候选 `80000000-…-0201`（挂在既有 job 上，该 job 已是试卷的
`current_result_job_id`，因此满足 `reviewable_job_clause()`），它只登记了一张配图产物
`70000000-…-0205`。同一 job 里题图那几条产物**不在**候选的 `figures` 里 —— 这正是「产物存在但没登记到
这个候选上」与「产物不存在」两种 404 的区分点。

## 取灯过程中修掉的三个夹具缺陷（都不是业务红灯）

三次失败都被识别为夹具错误，未计入红灯：

1. **候选的 `mineru_image` 产物没写 `checksum`**。题图入口不核 mineru 的 checksum，但候选配图入口会核
   `artifact.checksum == files.sha256`，缺了直接 409。种子的规则改为「所有产物都按实际字节算 checksum，
   夹具显式给出时照用」。
2. **存储键前缀不对**。`_read_artifact` 走 `_open_file_record`，它要求存储键第一段必须是 `uploads`
   （题图入口用的是另一套 `STORAGE_ROOT` 解析，所以之前没暴露）。候选配图的文件改为
   `uploads/figure-e.png`。
3. 第一版还漏了 `question_candidates` 的插入顺序与列集合，已在同一轮内修正。

## 红灯

**前态**：Java 侧尚未映射该路由（临时摘掉 `@GetMapping`，其余代码不变）。

```
Tests run: 3, Failures: 3, Errors: 0, Skipped: 0
  candidateFigureMatchesPythonBytesAndHeaders   expected: <200> but was: <404>
  artifactNotListedOnTheCandidateIs404          期望业务体，实际 {"detail":"Not Found"}
  unknownCandidateIs404                         期望业务体，实际 {"detail":"Not Found"}
```

## 绿灯

`run -- java-test -Ppostgres-it -Dit.test=AssetFigureIT,AssetCandidateFigureIT verify` 退出码 0：

```
tests 9  failures 0  errors 0  skipped 0
suites {'AssetCandidateFigureIT': {tests: 3, ...}, 'AssetFigureIT': {tests: 6, ...}}
```

同时跑 `AssetFigureIT` 是为了回归：夹具从 4 条产物扩到 5 条、`checksum` 规则也改了，必须确认题图那 6 项没有
被带坏 —— 结果 6/6 仍绿。

三个用例分别固定：候选配图的 content-type 为 `image/png`、**两侧都没有 Content-Disposition**、body 摘要
一致；「产物存在但没登记到该候选」与「候选不存在」两条 404 的业务体一致。

## 运行记录

| 项 | 值 |
| --- | --- |
| 红灯 runtime | `mathagent-test-840c2c809ae1`（已 `destroy`） |
| 绿灯 runtime | `mathagent-test-290683859414`（已 `destroy`） |
| schema head | `0037_model_usage_cost` |
| 夹具 | `stage2-assets-v1` |

## 未覆盖

`private_review_candidate` 为真时的非授权身份（403）与 `_read_verified` 的摘要不符（409）两条路径尚无夹具
覆盖，留给后续扩展。
