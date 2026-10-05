# S2-08 imports-19 逐题裁剪 PDF 证据

`GET /api/v1/imports/{job_id}/bundles/{question_key}/pdf`，隔离绿灯 4/4，runtime
`mathagent-test-2feb115c0692`（已 `destroy`，零残留）。夹具 `stage2-assets-v1`。

## 这条入口为什么难

它依赖「逐题确认材料」前态，而这份前态不在独立表里，而是 `import_jobs.stage_outputs["regions"]`
的 JSON，且层层引用：`regions.bundles.questions[key]` 只是**条目**，真正的 bundle JSON 存在它指向的
`question_source_bundle` 产物里；bundle 自身还要过 `compute_bundle_hash` 自洽、两个来源摘要
（`current_source_sha256` / `current_mineru_artifact_hash`）与数据库现状一致。

## 取灯过程（探针逐层定位）

用容器内探针直接调 `load_confirmed_bundle`，把「Python 返回 409」拆成可定位的失败点，逐层排掉：

1. **`SecurityConfig` 的 `denyAll`**：`/api/v1/imports/*` 只匹配一段，多段路由直接 403。已改为
   `/**` —— 这是通用缺陷，任何多段 imports 路由都会被误拦。
2. **产物 `file_type` 必须等于 `artifact_type`**：默认成 `question_figure`，读校验直接 404。
3. **结构修正**：`regions.bundles.questions[key]` 不是 bundle 本身，而是
   `{artifact_id, artifact_version, bundle_hash}` 条目。
4. **逐题 PDF 必须真的内嵌与片段 PNG 像素相同的图**：新增
   `fixtures/build_image_pdf.py`（单页单图、`/DeviceRGB`、8 位、FlateDecode、内容流
   `q w 0 0 h 0 0 cm /Im0 Do Q`、页面带 `/Rotate 0`、`Resources` 为只含 `XObject` 的间接对象）。
5. **`_mime` 判定顺序**：逐题 PDF 同时带 `png`（像素参数）与 `pdf`（容器类型），MIME 必须由 `pdf` 决定。
6. **Java 侧还缺「条目 → 产物 → bundle JSON」的间接**：把条目当 bundle 用，`crop_pdf_artifact_id`
   取到 null，`UUID.fromString(null)` 抛 NPE（变量名正好是 `name`），表现为 500。

第 1–5 项都是夹具/配置问题，第 6 项是 Java 实现问题。

## 绿灯

`run -- java-test -Ppostgres-it -Dit.test=AssetBundleIT verify` 退出码 0：

```
tests 4  failures 0  errors 0  skipped 0
```

四个用例：正确哈希返回 200（content-type application/pdf、两侧都没有 Content-Disposition、字节摘要
一致）；未知哈希 409「材料摘要与当前版本不一致」；过期修订号 409「材料修订已过期」；缺 `bundle_hash`
框架 422。
