# S2-08 imports-15 逐题裁剪预览证据

`GET /api/v1/imports/{job_id}/regions/{question_key}/preview?part=&revision=&bundle_hash=`，
隔离绿灯 16/16（与 imports-19～22、reviews-10/11 同一 IT 类，runtime `mathagent-test-a7d603ceb23e`，
已 `destroy` 且零残留）。

## 契约要点

- `part` 默认 0 且 `ge=0`；`revision` 可选 `ge=1`；`bundle_hash` 可选但给了就必须 64 字符。
- 给了 `bundle_hash` 时：先看 `regions.draft_bundles[question_key]` 是否命中，再退回确认材料；
  两者都不命中 → 409「裁剪预览与材料摘要不一致」。
- `regions.crops[question_key]` 不存在 → 404「题目裁剪不存在」。
- `part` 越界 → 400「裁剪片段不存在」。
- 预览产物必须是 `question_crop_preview` + `image/png`；修订号不符 → 409「裁剪预览已过期」。

夹具给 `regions` 补了 `crops = {q-crop-1: {preview_artifact_ids: [<0301>]}}`，
指向已有的 `question_crop_preview` 产物。

## 绿灯

```
tests 16  failures 0  errors 0  skipped 0
```

新增三例：默认 part 返回 200 `image/png` 且字节摘要与 Python 一致；`part=7` 越界 400；
未知 question_key 404。

## S2-08 十个入口至此全部落地

papers-03、qfigures-01、reviews-10/11/12、imports-15/19/20/21/22，全部有隔离绿灯。
剩余 S2-08.5 的 parity 对照与 S2-08.6 交接（parity 需人工批准基线）。
