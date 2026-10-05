# S2-08 reviews-10/11 候选来源材料证据

`GET /api/v1/question-candidates/{id}/source-materials/pdf` 与 `.../parts/{part_id}`，
隔离绿灯 13/13（与 imports-19～22 同一 IT 类，runtime `mathagent-test-fdc1c3c8f2df`，已 `destroy` 且零残留）。

## 与前四条的差别

授权链不同：这组走**候选侧**的 `candidate_for_mutation`（加锁 job 与 paper、可见性、取消/历史判定），
直接复用了 S2-04 已实现的 `ReviewQueryService.authorizeCandidate`，没有重写。

材料包定位也不同：不是从 `regions` 直接取，而是先读候选的 `split_evidence`，用它里面的
`question_key` 与 `bundle_hash` 去定位。夹具因此给候选 `80000000-…-0201` 补了
`split_evidence = {"question_key": "q-crop-1", "bundle_hash": <夹具里的 bundle_hash>}` ——
那份 bundle 早已在 `stage2-assets-v1` 里就位。

`part_id` 是 **str 不是 UUID**，必须匹配 `^[A-Za-z0-9_-]{1,64}$`，非法形状是 400
`Source part is invalid` 而不是 404。

## 绿灯

`run -- java-test -Ppostgres-it -Dit.test=AssetBundleIT verify` 退出码 0：

```
tests 13  failures 0  errors 0  skipped 0
```

新增三例：逐题 PDF 200（`application/pdf`、两侧都无 Content-Disposition、字节摘要一致）；
片段 PNG 200（`image/png`、字节摘要一致）；非法 part_id 400。

## 至此 S2-08 十个入口全部落地

papers-03、qfigures-01、reviews-10/11/12、imports-15 之外的全部（19/20/21/22）。剩下 imports-15
与 S2-08.5 的 parity 对照、S2-08.6 交接。
