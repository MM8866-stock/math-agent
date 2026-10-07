# J2-2 保留读取入口复测证据

**隔离 runtime**：`mathagent-test-632aac547715`（已 `destroy`，零残留）

J2-2 第 3 项要求「文件路径/对象授权、损坏摘要、MIME 及既有响应头在本期保留入口验证」。

命令：`test_environment run -- java-test -Ppostgres-it -Dit.test=AssetFigureIT,AssetCandidateFigureIT,AssetBundleIT verify`

```
tests 25  failures 0  errors 0  skipped 0
  AssetBundleIT           16/16
  AssetFigureIT            6/6
  AssetCandidateFigureIT   3/3
```

覆盖的保留入口：题图（mineru 与 question_figure 两分支、未关联 404、来源不齐备与 checksum 不符两条 409）、
候选配图、试卷标准 PDF（含单区间 Range 206 与未匹配路由 404）、逐题裁剪 PDF/图片/配图、
已确认来源包配图（省略哈希走当前确认版本）、候选来源材料的 PDF 与片段、逐题裁剪预览。
每个用例都与 Python 参考逐项比较状态、选定响应头与 body 摘要。

**未在本次覆盖**：宿主安全打开能力本身（`SecureDirectoryStream` 在 macOS + OpenJDK 21 上不可用，
当前退路是逐段 NOFOLLOW 校验 + 同句柄核验摘要，由 `AuthorizedAssetReader.mode()` 如实暴露）——
这一条仍需用户裁决，见 J2-1 核查记录。

## 追加：题目/试卷读取回归

J2-2 第 1 项要求「回归题目/试卷列表、详情、来源、审计、编辑及标准 PDF/已有题图」。

命令：`-Dit.test=QuestionQueriesIT,QuestionReadIT verify`（隔离 runtime `mathagent-test-8e652a3181e3`，已 `destroy`）

```
tests 13  failures 0  errors 0  skipped 0
```

两个类都是只读，可同夹具合跑。**必须单独跑的组**（会改共享状态，合跑会互相干扰）：
`PaperEditIT`（改试卷）、`QuestionEditIT`（改题目）、`QuestionDeletionIT`（删题目）、
`CandidateReviewIT` 与 `BatchReviewIT`（共用同一候选）。这是测试选择约束，不是缺陷。

## 追加：知识点/难度字段不丢失（J2-2 第 1 项）

静态核对（无需运行时）：

- `QuestionEntity` 映射了 `knowledge_points`、`difficulty_score`、`difficulty_label`
  （`QuestionEntity.java:76/80/83`）；
- `QuestionDto.Item` 与 `QuestionDto.Detail` 都带 `difficultyScore`/`difficultyLabel`
  （`QuestionDto.java:71-72`、`89-90`），`Detail` 另带 `knowledgePoints`（`:101`）。

因此这两个既有字段在 Java 读投影里没有丢失。**运行时的字段值一致性**由
`QuestionReadIT`（9 项，本次 13/13 的一部分）覆盖。
