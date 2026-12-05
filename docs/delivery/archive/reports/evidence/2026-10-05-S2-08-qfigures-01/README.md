# S2-08 qfigures-01 题图读取证据

本目录记录 S2-08 第二个纵向切片（`GET /api/v1/questions/{id}/figures/{artifact_id}`）的红灯与绿灯原始输出。
所有命令都在独占的隔离 runtime（`backend-tests` profile）内运行，未接触日常数据面。

## 本切片新增的夹具

`stage2-assets-v1`（`fixtures/stage2-assets.json` + `assets_seed.py`）是 S2-08 自己的前态，与
`papers-read-v2`、`questions-v1` 并列。题图读取要求 `processing_artifacts.file_id` 指向 `image/*` 的文件行，
且 `question_figure` 分支还要求 `checksum == files.sha256`、实读字节摘要一致、`size_bytes == len(raw)`，
因此字节不能写死在 JSON 里：夹具只给出尺寸与颜色，由 `fixtures/build_png.py` 生成确定性 PNG，种子自己算出
摘要与长度写库，读回时重新计算比对。

前态内容：Q1 配两张图（`mineru_image` 原图 + `question_figure` 需核来源），Q2 完全没有题图引用。

**取灯过程中修掉的两个夹具缺陷（都不是业务红灯）**：种子的插入顺序先后违反了 `import_jobs.paper_id` 与
`paper_questions.question_id` 两条外键 —— 先插 job 再插 paper、先插关联再插题目。这两次失败被识别为夹具错误
并修正，未计入红灯。

## 红灯

**前态**：Java 侧尚未映射该路由（临时摘掉 `@GetMapping`，其余代码不变）。Python 参考侧照常工作。

命令：`test_environment run -- java-test -Ppostgres-it -Dit.test=AssetFigureIT verify`
runner 按设计以 `TEST_DOCKER_COMMAND` 拒绝；JUnit XML 由 worker 复制到容器 `/tmp/java-it-reports`，在
`_quiesce` 重置 tmpfs 之前取出，即 `s208b-red-*`。

```
Tests run: 4, Failures: 4, Errors: 0, Skipped: 0
  mineruImageMatchesPythonHeadersAndBytes        expected: <200> but was: <404>
  questionFigureHasNoContentDisposition...       expected: <200> but was: <404>
  figureWithoutReferenceIs404                    期望业务体，实际 {"detail":"Not Found"}
  unknownArtifactIs404                           期望业务体，实际 {"detail":"Not Found"}
```

## 绿灯

命令同上，退出码 0；完整工具输出见 `s208b-green-run.json`：

```
tests 4  failures 0  errors 0  skipped 0
suites {'com.mathagent.backend.api.AssetFigureIT': {'errors': 0, 'failures': 0, 'skipped': 0, 'tests': 4}}
```

四个用例分别固定：`mineru_image` 分支的 content-type / content-disposition / content-length / etag /
accept-ranges 与 body sha256 与 Python 逐项相同（文件名是中文，走 RFC 5987 分支）；`question_figure` 分支
**两侧都没有 Content-Disposition**（Python 侧是内存 Response，Java 不得擅自补上），content-type 为
`image/png`，字节摘要一致；「题目未关联该产物」与「产物不存在」两条 404 的业务体一致。

## 运行记录

| 项 | 值 |
| --- | --- |
| 红灯 runtime | `mathagent-test-7ee47cab672d`（已 `destroy`） |
| 绿灯 runtime | `mathagent-test-2883fceea7cd`（已 `destroy`） |
| schema head | `0037_model_usage_cost` |
| 夹具 | `stage2-assets-v1` |
| 读取模式 | `NOFOLLOW_WALK`（宿主 macOS 不提供 `SecureDirectoryStream`） |

## 覆盖补充（同日第二轮）

第一轮只覆盖了成功路径，随后扩展 `stage2-assets-v1` 补上两条 409 拒绝路径：

- `70000000-…-0203`：`question_figure` 的来源元数据缺 `bundle_hash`；
- `70000000-…-0204`：`checksum` 与 `files.sha256` 不符（夹具显式给出错误的 64 位十六进制）。

命令同上，退出码 0，**6/6 绿灯**（`s208c-green-run.json`、`s208c-green-failsafe.xml`）。

**这两条没有红灯**：被覆盖的行为在上一轮提交里已经实现，只是当时没有夹具能触达。因此本轮是覆盖补齐而不是
新实现，没有可取的业务红灯 —— 如实记录，不把「实现早已存在」包装成「先红后绿」。

扩展夹具时又修掉一个夹具缺陷：`processing_artifacts` 对 `(import_job_id, artifact_type,
artifact_version)` 有唯一约束，新产物必须分配不同版本号。同样识别为夹具错误、未计入红灯。

## 仍未覆盖

**实读字节被篡改**与**超过 8 MiB** 两条 409 路径还没有夹具：前者要求 `files.sha256` 与磁盘字节不一致，
而 `assets_seed.readback` 目前强制两者相等；后者需要一份真正超过 8 MiB 的图片字节。两条都留给后续扩展
`stage2-assets-v1` 时处理。
