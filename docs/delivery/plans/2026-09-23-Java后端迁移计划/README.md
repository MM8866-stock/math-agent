# Java 主后端后续实施入口

- **修订日期**：2026-10-06。
- **状态**：**J2 已完成**（J2-1/2/3 均有提交与隔离证据）；**J3 进行中**（J3-1 的 **17 条路由全部交付**，
  J3-2 的 **4 条路由全部交付**，J3-3 的 RPC 入口与前端调用的路由已全部覆盖）；**J4 的部署说明已起草（未执行）**：[J4 切换操作说明（待执行）](../../reports/2026-10-06-J4-切换操作说明（待执行）.md)。
要点：切换点只有 `BACKEND_INTERNAL_URL` 一个变量（前端 rewrite 目标），回滚就是改回去；
**`worker`/`beat` 必须继续运行** —— 组卷网发现与逐题 LLM 这些保留的 R 能力仍由 Python Celery 执行，
Java 不消费这些任务。文档明确标注**尚未执行、停机演练与备份恢复验证也尚未做**。

**J4 未开始**。
  下表为各阶段实际状态，不是待办清单。
- **范围唯一来源**：[Java 主后端单次切换计划](../2026-09-23-Java后端迁移计划.md)。原职责不变，组卷网逐题 LLM 保留；向量/自动去重、不稳定识别管线和未接入旧模块仅暂停范围外未完成工作，已有成果保留。
- **核对基准**：迁移工作树 `feat/java-dual-backend`，本轮核对到 `98f71f4e`。实施前重新读取 HEAD/diff
  与实际验证证据，不以本页覆盖并行进度。

## 1. 当前应当做什么

**J3-3 计划里点名的 RPC 入口已全部交付**（批次提交/状态/取消发现、识别选项、
任务取消/重试/重处理/删除），隔离 `rpc-tests` 37/37。

**前端调用的路由已全部覆盖**：`lib/api/imports.ts` 的 19 条 `/imports...` 调用，
Java 覆盖 13 条、范围外 6 条（上传、区域确认/裁剪、识别实验）。
最后一条阻塞 `GET /imports/{job_id}/pages/{page_no}/preview` 已交付
（[J3-3h](../../reports/2026-10-06-J3-3h-原页预览RPC实施记录.md)）。
（`GET /imports/split-options` 不是缺口：**Python 也没有这条路由**，是既有死调用。）

**下一步是 J4**（隔离集成、停机演练、备份恢复验证、部署步骤与受控切换）。
**切换本身是部署参数**（`BACKEND_INTERNAL_URL` 指向 Java），不是前端代码改动。

**原页预览：夹具已能完整种入，卡在最后一步（2026-10-06，改动已回退）**：
`JOB_INSERT` 补齐 `stage_outputs` 列（17 个占位符对齐）后 **`create` 通过**，
`processing_artifacts` / `files` / 落盘 PDF 都已就位；IT 侧断言也已写好。
**预览仍返回 502，且 Python 侧无 traceback** → 又是 fail-closed 掩盖了业务文案。
`_read_standard_pdf` 的失败文案是 `ImportStageError("STANDARD_PDF_MISSING", "标准 PDF 不存在")`
（中文、未进白名单），最可能就是它。
**下一步（就一步）**：把 `app/rpc/errors.py` 里 fail-closed 分支的
`RPC_MESSAGE_REJECTED` 打印加上并保留，跑一次即可看到真实文案；
若是 STANDARD_PDF_MISSING，再查 Python 参考进程的 storage 根是否与
`/test-storage` 一致（`_open_file_record` 要按 storage_key 打开文件）。

**原页预览夹具：按正确配方改到的位置（2026-10-06，改动已回退）**：
`JOB_INSERT` 加 `stage_outputs` 列、`checked()` 的 job 键集加 `stage_outputs`、
插 `processing_artifacts`（stage=`preparing_pdf`、`checksum` 与文件 sha256 一致）、
`files` 行与 storage 落盘都已接上；`create` 现在报 **`IndexError: tuple index out of range`**
（多半是 `JOB_INSERT` 列数与 VALUES/参数个数没对齐，或 readback 里某处按位置取值）。
**下一步**：核对这三处的个数是否一致，再跑 create。改动已回退。

**原页预览的夹具需求已查清（2026-10-06，纠正了我先前两次的错误配方）**：
`page_preview` 走的 `_read_standard_pdf`（`services/imports/stages/layout.py:709`）
**不看 `papers.standard_file_id`**，而是：

1. `job.stage_outputs["preparing_pdf"]["artifact_id"]` → `processing_artifacts` 行；
2. 该行的 `file_id` → `files` 行，且 `artifact.checksum == file.sha256`；
3. 再从 storage 读该文件的字节，并核对 sha256。

任一缺失就抛 `ImportStageError("STANDARD_PDF_MISSING", "标准 PDF 不存在")`，
文案未进白名单 → **fail-closed 成 502**（这就是预览 502 的真因）。

**所以正确的夹具改动是**：给目标 job 写 `stage_outputs={"preparing_pdf":{"artifact_id": ...}}`、
插一行 `processing_artifacts`（含 `file_id`/`checksum`）与 `files` 行，
storage 里放 `parity/fixed.pdf`。**我先前改的 `papers.standard_file_id` 与 `content_hash`
是无关的**（可保留也可撤），`JOB_INSERT` 也要加 `stage_outputs` 列。

另外已本地验证：`render_page_preview(build_pdf(), 1)` 返回 4108 字节的 PNG，
**页码是 1 基**（0 抛 `CropError: 预览页码无效`）。

**更正：上一条把 MODEL_NOT_CONFIGURED 归给预览是错的（2026-10-06 复核）**：
- `region_review.page_preview` **不调用** `freeze_embedding_binding_snapshot`
  （它只做 `_job_for_actor` → `_read_standard_pdf` → `render_page_preview`）；
- 那条 `MODEL_NOT_CONFIGURED` 文案在三处白名单里**都不存在**（grep 均为 0），
  它来自 `retryImportJobOnlyAcceptsFailedJobs` 里「重试 legacy 失败任务」那一步，
  与预览无关 —— RPC 日志是整轮累积的，我按单条行做了错误归属。

**预览 502 更可能的真因**：`page_preview` 的失败路径是
`except CropError → BusinessError(VALIDATION_ERROR, str(exc))` —— **动态文案**，
必然被 fail-closed 成 502。**下一步**：在容器里直接调
`render_page_preview(build_pdf(), n)` 确认 n 的有效范围，并把这条动态文案
改成固定文案 + 明细（或加进白名单），真实错误才会透出。

**原页预览的 502 已定位到真实业务错误（2026-10-06）**：在 `app/rpc/errors.py` 的
fail-closed 分支加了「打印被拒文案」后，日志出现
`RPC_MESSAGE_REJECTED code=MODEL_NOT_CONFIGURED message='Active question embedding
binding is required before creating an import job'` —— **502 只是这条业务错误被
白名单挡掉后的表象**。夹具与 IT 其余部分都已就绪（`create` 通过、断言已加）。
**下一步**：查 `page_preview` 这条链路为什么会走到 `freeze_embedding_binding_snapshot`
（`region_review.page_preview` → `_job_for_actor` / `_read_standard_pdf`），
或者把该文案加进三处白名单让真实错误码透出，再据实处理。
（另外这条打印本身值得常驻 —— 与 `Docker.call`、`_expect` 是同一类改进。）

**原页预览夹具：最新进展（2026-10-06，改动已回退）**：按下面四个约束改完后
**`create` 已经通过**（夹具能种进去），卡在最后一步 ——
`GET /imports/{job}/pages/{n}/preview` 返回 **502 `RPC_PROTOCOL_ERROR`**，
而 Python 侧 `rpc-faults/rpc-true-.log` **没有 traceback**，说明是
`RpcErrorMapper` 拒绝了某条业务文案（fail-closed）。`page_preview` 的失败文案
里 `CropError` 那条是**动态字符串**（未进白名单），因此渲染出错时会变成 502 而不是原始错误。
**下一步**：临时把 `_safe_message` 的拒绝改成打印原文，或直接在容器里调
`page_preview` 看真实异常；同时确认 `page_no` 是 0 基还是 1 基（0 与 1 都试过，均 502）。

**原页预览夹具：已推进到的位置（2026-10-06，改动已回退）**：按配方改完后，
`create` 逐个暴露了三个前置约束，**都已解决**，卡在第四步：

1. `checked()` 里的键集是**字面量**，不是模块常量 —— 加 `standard_pdf` 要改那里；
2. `env_seed._location` 要求 `storage_key` **恰好等于** `env_seed.STORAGE_KEY`（`"parity/fixed.pdf"`），
   自定义路径会报 `UNSAFE_STORAGE_PATH`；
3. 用标准 key 后 seed 成功，`readback` 抛 **`SAMPLE_MISMATCH`**（`rpc_seed.py:208` 附近）——
   因为 `UPDATE papers SET standard_file_id/content_hash` 改了 `papers` 行，
   而 `readback` 逐列比对 `papers`。**下一步就在 `rpc_seed.readback` 的 papers 比对处
   把这两列纳入**（或改成只比对夹具声明过的列）。
4. 之后才轮到 IT 侧加「200 + image/png」断言。

另外：`Docker.call` 的失败打印已作为独立提交落在树上（`8255ab5a`），
排查时先确认 `grep -c DOCKER_FAIL tools/migration_parity/test_docker_environment.py` 是 1。

**剩下两处缺口的施工配方（2026-10-06 读源码得出，可直接照做）**：

- **原页预览成功渲染**：需要「有标准 PDF 的试卷」。`read_seed.seed` 里有现成模板：
  `pdf = env_seed.build_pdf()` → `path = env_seed._location(storage, storage_key, create_parent=True)`
  → `output.write(pdf)` → `cursor.execute(env_seed.FILE_INSERT, (id, storage_key, filename,
  len(pdf), sha256, created_at))`，再把 `papers.standard_file_id` / `content_hash` 指过去。
  `rpc_seed` 目前只有不带这两列的 `PAPER_INSERT`，要补一个带 `standard_file_id` 的变体、
  一张 `files` 行与一次落盘；`rpc_seed.seed` 的签名也要加 `storage` 参数（调用处同步）。
- **成功重处理**：`reprocessing.create_reprocess_job` 要求父任务终态 + 来源产物
  （`markdown_artifact_id` 或已校验的标准 PDF）。**做预览那一步时顺手就能满足**——
  同一个标准 PDF 既是预览的素材，也是重处理的来源产物，两处可以一起补。

**流程要求（本会话的教训，务必遵守）**：动夹具前**先一次配齐两处诊断** ——
① `Docker.call` 的失败命令与 stderr（现已常驻，不用再加）；
② worker 把私有目录拷到 `/test-storage/java-it-debug`，再读
`dbg/project/target/failsafe-reports/*.txt` 看断言差异。
缺任何一个都会白跑一整轮：本会话在「成功删除」「成功重试」上各绕了数轮。

**成功重处理：本轮已把夹具推到「业务逻辑走通」的程度（2026-10-06，改动已回退）**：
补上向量绑定的 `parameters`（`dimension=1024`、`encoding_format="float"`、
`vector_text_version` —— 见 `embeddings.from_models` 的逐项校验）与 `question_split` 绑定后，
**重处理用例已经通过**，剩余失败全是**夹具能力提升后的连带断言**：

- `retryImportJobOnlyAcceptsFailedJobs`：legacy 失败任务现在能真的重试成功（202 而非 422）；
- `recognitionOptionsReportStructureAndUnavailablePaths`：两条路径现在都可用、
  `default_mode="vision_llm"`、`layout`/`zjw_question` 均 available；
- 这两处的期望值需要一并更新（属正确的连带影响，不是回归）。

**下一轮直接做这三处断言更新即可**（夹具侧已完备）。

**成功重处理：最后一层是向量绑定快照本身（2026-10-06，读源码得出）**：
被拒文案 `Active question embedding binding is invalid` 来自
`embedding_snapshot.py:100` —— 绑定查到了，但
`EmbeddingBindingSnapshot.from_models(binding, provider_revision)` 抛了
`EmbeddingRepositoryError`。**下一步就读 `from_models`**，看它对 binding/revision
还要求什么（很可能与 revision 的 model_configs、或 binding 的 embedding_version
命名规范有关）。**不要再猜**——这一处我已经猜了四层（列名、URL、thinking_levels、
jsonb），每层都是读一次源码就能解决。

另：夹具加了视觉绑定后，`recognitionOptionsReportStructureAndUnavailablePaths`
里「两条路径都不可用」的断言要改（`vision_llm` 现在 available=true）——
这是夹具变更的正确连带影响。

**成功重处理：夹具已能带三条绑定种入（2026-10-06，改动已回退）**：
`thinking_levels` 用 `json.dumps(["off"])`、`default_thinking_level="off"`、
视觉模型 `supports_images=True`、三条绑定（embedding / layout / vision）都用
`model_seed` 的 INSERT 且 jsonb 参数走 `json.dumps` —— **`create` 已通过**。
IT 侧用例与连带断言（`bySource` 3→2、legacy 重试期望改 400）也已写好，
**但运行仍失败，且没取到 failsafe 报告** —— 因为 `create.json` 是旧的，
`copy.sh` 拿错 run_id。**下次务必让 `create` 的输出写进 `create.json`**
（即用 `run.sh` 那样 `> create.json`），否则取不到断言差异。

**成功重处理：识别绑定这一关的要点（2026-10-06，读源码得出，改动已回退）**：
`RECOGNITION_MODEL_UNAVAILABLE` 来自 `refresh_region_selection` 对 ZJW 分支要求的
`question_layout`（images=False）与 `question_extract_vision`（images=True）两条绑定。
补绑定时有**两个已踩过的坑**：

1. `model_seed.MODEL_INSERT` 的 `thinking_levels` **必须包含 `default_thinking_level`**
   （我写 `[]` + `"off"` 违反 CHECK 约束，整批回滚、连故障注入用例都红）；
   正确写法是 `["off"]` + `"off"`。
2. 视觉绑定还需要该模型条目 `supports_images=true`，否则 `binding_images_ok` 判否。

补齐后应能在 `_create_zjw_reprocess` 一路走到建子任务。**本轮仍未复测成功**，
夹具改动已整体回退。

**成功重处理：再往前一层（2026-10-06，改动已回退）**：URL 改成
`https://zujuan.xkw.com/1234p5678.html` 后，错误从「来源地址无效」变为
**`RECOGNITION_MODEL_UNAVAILABLE`** —— 说明地址这一关过了，
下一关是**逐题识别的定位/视觉绑定**（`freeze_region_selection` 需要
`question_layout` 与 `question_extract_vision`）。我加了这两条绑定与一条
`model_provider_models` 条目，但**那次 `model_seed.MODEL_INSERT` 的参数个数没对齐**，
导致夹具半写入、连故障注入用例都红了（13 errors）——**改动已整体回退**。
**下一步**：补这两条绑定时同样**逐字抄 `model_seed` 的 `MODEL_INSERT`/`BINDING_INSERT`**
（列多、易错），并用 `len(args) == sql.count('%s')` 自检后再跑。

**成功重处理：来源地址的两条硬约束（2026-10-06，读 `url_rules.py` 得出）**：
`require_detail_url` 要求 **主机名恰好是 `zujuan.xkw.com`**（`SOURCE_PAGE_HOST_RE`），
且路径匹配 **`/\d+p\d+\.html`**（`DETAIL_URL_RE`）。我先后用过
`https://www.zujuan.com/papers/1`（主机与路径都不对）与
`https://www.zujuan.com/1234p5678.html`（主机不对），所以一直报
`逐题重新识别来源地址无效`。**正确形式**：`https://zujuan.xkw.com/1234p5678.html`。
本轮已改到该形式但未及复测。**不要再猜 URL 形式** —— 直接读 `url_rules.py`。

**成功重处理夹具：最新状态（2026-10-06，改动已回退）**：模型绑定三行
（逐字抄 `model_seed` 的 INSERT）、`zjw_source`（URL 用合规的
`https://www.zujuan.com/1234p5678.html`，`require_detail_url` 的正则是
`/\d+p\d+\.html`）、`readback` 放宽 source_provider 都已就位，**`create` 通过**；
IT 侧 `bySource` 3→2、legacy 重试期望改 400 也已改对。**剩重处理本身仍 400**，
最后一层文案未取到 —— 因为 worker 的 failsafe 报告拷贝钩子是在 `create` **之后**
才加进 `tools/` 的，镜像里没有它。**下次务必先加钩子再 create**（顺序：改 tools →
create → run），否则拿不到断言差异。

**成功重处理夹具：本轮推进到的位置（2026-10-06，改动已回退）**：
模型绑定三行（**逐字抄 `model_seed` 的 INSERT**，这是上一轮语法错的解法）、
`zjw_source`、`readback` 放宽 source_provider 都已就位，**`create` 通过**；
IT 里 `bySource` 3→2、legacy 重试的期望改为 400 VALIDATION_ERROR 也已改对，
**只剩重处理本身仍 400**。被拒文案依次是：

1. `逐题重新识别来源地址无效` —— `require_detail_url` 的详情页正则要求
   **`/\d+p\d+\.html`**（`url_rules.py:42`），夹具原来用的 `/papers/1` 不匹配；
   已改成 `https://www.zujuan.com/1234p5678.html`；
2. 改完后仍 400，**未再取到新的被拒文案**（下一轮先看
   `rpc-faults/rpc-true-.log` 里的 `RPC_MESSAGE_REJECTED`）。

另注：夹具加了向量绑定后，legacy 重试的失败点从 `MODEL_NOT_CONFIGURED`
前移到切题模型（`question_split` 绑定仍缺），所以那条用例的期望值要一并更新。

**成功重处理夹具：最后一次尝试的进度（2026-10-06，改动已回退）**：
模型绑定三行 + `zjw_source`（改 `papers.source_provider='zjw'` 与两处 `source_url`）
+ `readback` 放宽 source_provider 断言都已写好，`fixture()` 校验通过；
`create` 报 **`psycopg2.errors.SyntaxError: syntax error at or near "90000000"`**
（绑定行的 id）—— 说明 `model_bindings` 那条 INSERT 的 SQL 文本本身有问题
（占位符个数虽对，但语句结构有误）。**下一步**：把那条 INSERT 打印出来逐字核对，
或直接抄 `model_seed.BINDING_INSERT` 的写法（它已在 stage2-models-v1 上验证过，
注意 `status` 用的是 `CAST(%s AS model_binding_status_enum)`）。

**成功重处理：已查明真实依赖（2026-10-06，读实现得出）**：
`_create_zjw_reprocess`（`reprocessing.py:347`）要求两件事，且**都不是加一列能解决的**：

1. `paper.source_provider == "zjw"` **且** `parent.stage_inputs["source_url"]` 是字符串
   —— 夹具的 `PAPER_INSERT` 写的是 `local_upload`，而改它会牵动
   `readback` 的 source_provider 断言与 `bySource` 过滤用例；
2. **无条件** `await freeze_embedding_binding_snapshot(db)`
   —— **需要一条 active 的向量绑定**，`stage1-rpc-v1` 完全没有。

**所以成功重处理的前提是给该夹具补模型绑定行**（provider + model + binding），
这与「成功重试」当初的 legacy 路径是同一个要求。**建议**：把这三行做成夹具里
一组可选的 `model_binding` 段落，供重试/重处理共用；或直接接受该缺口，
在报告里如实登记为「需带模型绑定的 RPC 夹具」。

**成功重处理的下一步（2026-10-06 收尾时的状态）**：被拒文案是
`逐题重新识别缺少有效来源地址`。已试过给 `papers.source_url` 与 `import_jobs.source_url`
补值（前者 `readback` 不比对、后者 `JOB_INSERT` 无该列，用 UPDATE 补），**仍报同一条**。
**所以那条校验读的既不是这两列** —— 下一步先读 `_create_zjw_reprocess` 的实现
（`services/imports/reprocessing.py`），看它到底从哪里取来源地址，再改夹具。
**不要再猜列名**（这一处我已猜错三次：`papers.standard_file_id`、`papers.source_url`、
`import_jobs.source_url`）。

**成功重处理：真因已定位到文案（2026-10-06，改动已回退）**：用 ZJW 任务后 400 的
被拒文案是 **`逐题重新识别缺少有效来源地址`** —— `_create_zjw_reprocess` 要求来源试卷
带 `source_url`，而夹具的 `PAPER_INSERT` 不写这一列。
**下一步**：在夹具里给那张试卷补 `source_url`（`UPDATE papers SET source_url=...`，
注意 `readback` 不比对这一列，所以无需改断言），再把重处理用例排在重试用例之前
（重试会把任务改成 queued，重处理要求终态）。改动已回退。

**成功重处理：已推进到的位置（2026-10-06，改动已回退）**：
- legacy 任务（如夹具的成功任务）走 `require_active_split_model`，夹具无绑定 → `MODEL_NOT_CONFIGURED`；
- 改用 **ZJW 任务**（`_create_zjw_reprocess` 不需要绑定）后，错误变成
  **400 `VALIDATION_ERROR`**（文案被 fail-closed）。**下一步**：照预览那次的做法，
  临时在 `app/rpc/server.py` 的兜底 `except` 加堆栈打印（定位后撤掉，RPC 服务刻意不记录异常），
  一次即可看到 `_create_zjw_reprocess` 里缺什么；
- 注意用例顺序：重试会把该任务改成 queued，因此**重处理要排在重试之前**。

**验收缺口：全部关闭（2026-10-06）** —— 409 终态分支、成功删除、成功重试、
原页预览成功渲染、成功重处理（[J3-3l](../../reports/2026-10-06-J3-3l-成功重处理验收记录.md)）。
隔离 `rpc-tests` **40/40**；`mvn verify` 152 全绿；前端调用的 19 条 `/imports...` 路径全部覆盖。
**J2 与 J3 的交付已完成，下一步是 J4**。

**验收缺口现状（2026-10-06 更新）**：已关闭 **409 终态分支**、**成功删除**、
**成功重试**、**原页预览成功渲染**；隔离 `rpc-tests` **40/40**。
**只剩一处**：成功重处理 —— 与预览共用同一份标准 PDF 素材（`processing_artifacts`
+ `files` + `<storage>/uploads/` 落盘），夹具已具备，只差它自己的前置条件。

**验收缺口现状（2026-10-06）**：已关闭 **409 终态分支**、**成功删除**、**成功重试**
（[J3-3i](../reports/2026-10-06-J3-3i-成功删除验收记录.md)、
[J3-3j](../reports/2026-10-06-J3-3j-成功重试验收记录.md)）；隔离 `rpc-tests` **40/40**。
**剩两处**：成功重处理（需新增产物行）、原页预览成功渲染（需 `standard_file_id`
且 `/test-storage` 里有真实 PDF；`rpc_seed` 目前不写文件，可照 `read_seed` 补）。

**待补的验收缺口**（都需要新的夹具）：成功重试、成功重处理、成功删除与级联计数、
原页预览成功渲染 —— 现有 `stage1-rpc-v1` 没有模型绑定、没有已校验产物、没有标准 PDF。

**补「成功删除」夹具时的两个卡点（2026-10-06，均已定位，改动已回退）**：

1. **`Docker.call` 吞掉了失败命令与 stderr**。它只抛稳定错误码 `TEST_DOCKER_COMMAND`，
   排查时等于盲猜。临时在 `call` 里把失败命令与 stderr 尾打出来之后，两次失败立刻现形。
   **建议把它做成常态**（或在 `--debug` 下开启）——本轮为它花掉的时间本可省下。
2. **夹具校验有两处硬编码 3**：`current != [True, True, False]` 与
   `jobs[0]["id"] < jobs[1]["id"] < jobs[2]["id"]`。加第 4 个任务会撞上，
   报的是笼统的 `INVALID_FIXTURE`。应改成按长度断言。
3. 修好前两条后，失败变成 **`TEST_JAVA_WORKER_REFUSED`**。再给 worker 的兜底
   `except Exception` 加 traceback 后，真因是 **`test_java_worker.py` 从 stdin 读到空串**
   （`json.loads('')` → `JSONDecodeError`），即 `docker exec -i` 没把请求投递进去。
   **更正**：先前判断「这是隔离环境在遗留资源下的不稳定、与夹具无关」是**错的**。
   用同一个「先清干净 `label=mathagent.test.run` 的容器/网络/卷、再 create+run」的脚本，
   **基线（HEAD）稳定跑绿 38/38，加上这份夹具改动就稳定失败** —— 所以**是这次改动引起的**，
   不是环境。已排除的解释：与夹具内容无关（`create` 成功、失败发生在 worker 阶段）。
   **实测结果（worker 侧打 `len(raw)`、runner 侧透出 stderr）**：
   - 第一次调用（preflight）：`bytes=4019`、rc=0，正常；
   - 第二次调用（java-test）：**`bytes=4095`、rc=2 `TEST_JAVA_WORKER_REFUSED`**。

   **所以不是空 stdin，也不是 64 KiB 超限**（先前两个猜想都不对）。
   把 `raw` 前后各 120 字节也打出来后：**preflight 那次（4019 字节）头尾都是完整 JSON**，
   说明投递机制本身没问题；失败的是**第二次调用**（4095 字节）。
   打印语句在 `json.loads` **之前**，所以「打印了 4095 却 REFUSED」只说明
   **失败发生在 `json.loads` 之后的 `execute(request)` 里**，不是解析失败 ——
   先前看到的 `JSONDecodeError` 来自另一次调用（夹具探针那一路）。
   **最终结论（推翻了我自己前面全部的「环境/投递」猜测）**：worker 的
   `TEST_JAVA_WORKER_REFUSED` + runner 的 `TEST_DOCKER_COMMAND` **是 IT 失败时的正常信号**，
   不是故障 —— `reports()` 要求零失败，任何一条 IT 红都会走到这条路。
   **真正的失败一直在 `failsafe-reports/*.txt` 里**，那里直接写着断言差异。
   **排查 RPC IT 红灯的正确顺序：先 `docker cp <java>:/test-storage/java-it-debug/...`（需临时加
   一份私有目录拷贝）或直接读 failsafe 报告，不要先怀疑 stdin / 源码指纹 / 磁盘。**
   本轮我在错误方向上花了大量余量，教训记在这里。

   **补「成功删除」夹具的实测结论（下次从这里接着做）**：给 `stage1-rpc-v1`
   加第 4 个任务后，**普通用户的列表也变成 3 条**（`listMatchesRealQueryFieldsOrderingAndVisibility:139`
   报 `expected 2 but was 3`）—— 我原以为把可丢弃任务挂到 `other` 的批次下就能让它对普通用户不可见，
   **实测不成立**：`list_import_jobs` 的可见性**不是按批次创建者判的**（夹具里 job 行本身没有
   `created_by`）。**下一步先读 `backend/app/services/imports/queries.list_import_jobs` 的可见性条件**，
   据此把可丢弃任务造成的影响隔离到最少几处断言，再改：
   - `:139`（用户列表 total）2→3
   - `:159`（管理员列表 ids）3→4
   - `:182`（分页）2→3
   - `RpcAuthIT.legalTokenIsIndependentlyVerifiedAndServed` 一处
   - 两个类的零写读回 `import_jobs` 3→4（跨类需放宽为下界）
   本轮余量不足以改完并复测，夹具改动已回退。

   历史记录（供参考，均已被推翻）：给 worker 兜底 `except` 加 traceback 后，栈是
   `execute` → **`test_java_worker.py:197  result['suites'] = reports(...)`** → `json.loads` 读到空文件。
   也就是说 **maven 的 IT 阶段跑完后，worker 校验 failsafe 报告那一步炸了**，
   与 stdin、源码指纹都无关（先前两个猜想再次被排除）。
   栈里 `reports()` 自身的帧被截断，且 `reports()` 只解析 XML、不解析 JSON ——
   说明真正读 JSON 的是它**调用链下游**的某个校验（`checked_args` 一路）。
   **下一步（一条命令）**：把 traceback 完整打出来（不要截断）并 `ls failsafe-reports/`，
   看是不是报告目录为空或含空文件 —— 那意味着 IT 根本没跑起来。
   本轮余量耗尽，夹具改动已**整体回退**，未留在树里。 组卷网批次三元组与任务取消/重试已交付并有隔离证据
（[J3-3a](../../reports/2026-10-06-J3-3a-组卷网批次状态RPC实施记录.md)、
[J3-3b](../../reports/2026-10-06-J3-3b-组卷网提交与取消发现RPC实施记录.md)、
[J3-3c](../../reports/2026-10-06-J3-3c-导入任务取消与重试RPC实施记录.md)）。
`reprocess`/`delete` 会新建或级联删除 `import_jobs` 行，届时隔离环境要给 `import_jobs`
补 INSERT 授权（现在只有 UPDATE/DELETE）；级联删除还会碰多张表，先确认授权矩阵再动代码。
**J3-3 收口后即可进入 J4**（隔离集成、停机演练、备份恢复、部署步骤与受控切换）。

**补「成功删除」夹具：已读到哪一步（2026-10-06，改动已回退）**：
`queries.list_import_jobs` 的可见性是
`or_(Paper.current_result_job_id == ImportJob.id, mineru_review_visibility(identity))`
—— 与批次创建者无关。据此把可丢弃任务设为 `current_result=False` + 空 `stage_inputs`，
**实测仍在普通用户列表里出现**（`:139` 报 `expected 2 but was 3`），
说明 `mineru_review_visibility` 的口径比预期宽。
**下一步就查 `mineru_review_visibility`**，确认它对空 `stage_inputs` 返回什么；
之后要么换一种不可见写法，要么直接接受这 5 处计数改动（`:139`/`:159`/`:182`/
`RpcAuthIT` 一处/两个类的零写读回）。

**剩下三处验收缺口的最小改法（2026-10-06 读源码得出，供直接施工）**：

1. **成功重试**：`control.retry_job` 对 legacy 流水线会调
   `freeze_embedding_binding_snapshot`，夹具没有向量绑定 → `MODEL_NOT_CONFIGURED`。
   **更正（2026-10-06 实测）**：我先前「只要设 `pipeline_version=zjw-question-llm-v1`
   就行」的判断是**错的**。`refresh_region_selection` 对 ZJW 确实会走到 `return False`，
   但**在那之前先调 `recognition_fields(inputs)`**，而它对 ZJW 要求
   `recognition_mode=MODE_VISION`、`review_policy=two-human-gates-v1`，以及
   `layout_binding` / `extract_binding` / `mineru_config` / `layout_config` 四个冻结快照字典
   —— 夹具都没有，于是重试返回 **400 VALIDATION_ERROR**（文案被 fail-closed 成通用提示）。
   **定位到的失败点**：把 `Docker.call` 的失败信息打出来后看到，`create` 里失败的是
   **`rpc_seed.seed()` 的 `checked(value)`（夹具校验）**，抛 `INVALID_FIXTURE`；
   而同一份夹具在宿主用 `$HOME/.venvs/shared/bin/python3` 调 `rpc_seed.fixture()` **能通过**。
   两侧差异（容器是 3.14 + `-I`）尚未查明，**下一步就是查这个差异**——
   在容器里直接跑 `rpc_seed.fixture()` 看是哪条校验挂，别再猜。
   （另：`Docker.call` 的失败打印应当**长期保留或做成开关**，本轮它一次就把问题从
   「TEST_DOCKER_COMMAND 玄学」变成了一行具体位置。）

   **ZJW 需要的只是纯 JSON**：`recognition_fields` 对 ZJW 只校验
   `recognition_mode=vision_llm`、`extract_binding` 是字典、有 `source_edition`
   —— 不需要任何 DB 行。**实测加上这三项后，`create` 反而失败（`TEST_DOCKER_COMMAND`，
   没定位到是哪条 docker 命令，因为 `Docker.call` 的调试打印当时已撤掉）**。
   所以成功重试的下一步是：**先把 `Docker.call` 的失败命令与 stderr 打印加回来**，
   再看 create 里哪一步挂了（很可能是 5 条 job 让某处夹具校验或 seed 落库失败）。
   本轮改动已回退，未留在树里。
   **但**按 `mineru_review_visibility` 它会走出 legacy 分支，列表可见性随之改变
   （与「成功删除」同一个坑）：`current_result=False` + 挂在某个用户批次下时，
   该用户与管理员会各多看到一条。**做法**：新增第 5 个专供重试的失败任务，
   并同步这几处计数——管理员与所属用户的列表 total/ids、两个类的零写读回 `import_jobs`。
2. **成功重处理**：需要父任务终态 + 已校验产物（`standard_file_id` 等），
   `stage1-rpc-v1` 都没有，要新增产物行。
3. **原页预览成功渲染**：需要试卷有 `standard_file_id` 且 `/test-storage` 里有真实 PDF；
   `rpc_seed` 目前不写文件，要照 `read_seed` 的做法补。

**一条方法教训**：「成功删除」那几轮我在试错上耗掉了大量余量，
最后是**先读 `list_import_jobs` / `mineru_review_visibility` 的判定逻辑**才一次做对。
这三处请同样先读判定逻辑再动手。

**RPC 502 的排查入口（2026-10-06 实测，务必先看这里）**：Java 的 502 有三个来源 ——
`RpcErrorMapper.map` 的 catch（会打印）、`PythonCapabilitiesClient.call` 的通用 catch（会打印）、
以及 **transport 兜底分支（什么都不打印）**。三处都没有堆栈，就说明是
「Python 侧未捕获异常 + 无 trailer」→ Java 落到兜底分支。
**Python RPC 服务的完整 traceback 在 `rpc-faults/rpc-<fault>.log`**
（`RpcTestServer` 把子进程 stdout/stderr 重定向到那里）。`recognition-options` 的 502
正是这样定位的：它调 `freeze_embedding_binding_snapshot` → 对 `model_bindings` 做
`SELECT ... FOR UPDATE`，而只读事务里 PostgreSQL 直接拒绝。
**结论：「只读」分类看的是实现是否取锁，不是有没有改数据。**

**隔离 runtime 的一个运维陷阱（2026-10-06 实测）**：每次 `create` 都会按源码内容构建一个新镜像
（tag 是 `build_context_sha256` 前 24 位），因此每个提交都会留下一个约 1.7 GB 的
`mathagent-s1-test:*` 镜像。攒到 128 个后 Docker VM 磁盘写满，`pg` 容器直接
`initdb: No space left on device` 退出，runner 只报 `TEST_DOCKER_PG_NOT_READY`，
**看不出是磁盘问题**。处置：删除**未被任何容器占用**的 `mathagent-s1-test:*` 镜像
（本次释放约 74 GB），不要 `docker system prune`、不要动卷 —— 日常服务的卷和
其他会话的运行中镜像都在里面。

**验收缺口**：J3-2 的 `today`/`7d`/`30d` 相对窗口与按月分桶仍未验（夹具时间戳写死，
需要跨 60 天的夹具）；成功重试导入任务在 `stage1-rpc-v1` 下不可达（夹具无模型绑定）。
**已关闭**：取消发现的 409 终态分支 —— 夹具加了第三个终态批次，现在有隔离证据
（[J3-3d](../../reports/2026-10-06-J3-3d-取消发现终态分支隔离验收.md)）。
已完成的不重做、不主动停用；未开始的暂缓项不实施。**

J3-1 的 6 条出站路由（`PATCH`/`probe`/`discover-models`/`{id}/test`/`GET {id}/models`/
`activate` 对话分支）只验到失败路径：隔离 runtime 无外网，SSRF 守卫只放行公网地址，
指向 127.0.0.1 的替身会被拒。成功路径要么用真实外部提供方（**需另行授权**），
要么准备一个绑定在公网地址上的模型替身。**在此之前不得声称这些路由已验收。**

后续仅保留三个阶段：

| 阶段 | 可使用的交付 | 依赖与当前状态 | 计划 |
|---|---|---|---|
| J2：保留业务收口 | 题库/试卷管理、适用候选审核 | **已完成**：J2-1 核查、J2-2 资产/删除收口、J2-3 组卷网候选写路径，均有隔离证据 | [阶段2现行步骤](2026-09-29-阶段2-查询管理与审核实施计划.md) |
| J3：模型与组卷网闭环 | Java 管理配置/用量费用，组卷网逐题经 Python 执行并由 Java 审核入库 | **进行中**：J3-1 **17/17**、J3-2 **4/4** 条路由全部交付（另有 Fernet、SSRF 准入/解析、出站传输三块前置）；J3-3 已交付组卷网批次三元组（状态/提交/取消发现），任务控制入口待做 | [阶段3重写计划](2026-09-29-阶段3-模型中心与任务隔离实施计划.md) |
| J4：集成验收与一次切换 | 保留业务在 Java 主入口可用，完成隔离停机演练，再经授权实际切换 | **未开始**；依赖 J3 必需业务验收 | [阶段4重写计划](2026-09-29-阶段4-RPC完整接入与模式切换实施计划.md) |

[阶段5文件](2026-09-29-阶段5-长期双维护实施计划.md)现仅维护本期结束条件与后置事项，**不是第四个必做阶段**。远期功能不拆实施任务，不预建基础设施。

## 2. 复用已有交付，不重做、不冒充新验收

| 既有工作 | 新范围处理 |
|---|---|
| S1-01～S1-06 Java 基座、鉴权/JPA/错误、两个 R 读 RPC | 复用；[阶段1报告](../../reports/2026-10-04-S1-06阶段1门槛与交接验证.md)是历史证据 |
| S2-01 查询、S2-02 审核读取、S2-03 编辑及已有基线 | 已完成且验证通过的实现保留，包括已有相似查询，不主动停用；[S2-01](../../reports/2026-10-04-S2-01题目与试卷关联读验证.md)、[S2-02.5](../../reports/2026-10-05-S2-02-05审核读取流程对照与批准基线验证.md)、[S2-03](../../reports/2026-10-05-S2-03正式题版本化编辑实施记录.md)；保留代码不等于承诺切换后完整可用 |
| S2-04 普通候选、S2-05 批量审核、S2-06 策略 | 保留已有实现和局部隔离证据；补保留业务缺口与组卷网候选契约验证，仅实际解耦时补无向量场景，不把旧绿灯冒充新范围完成 |
| S2-07 单题删除 | 复用；试卷删除与引用保护仍需收口 |
| J2-1 成果核对与阻塞核查 | 结论见[J2-1 报告](../../reports/2026-10-05-J2-1成果核对与阻塞核查.md)与[四张 C 依赖卡](../../reports/2026-10-05-阶段2到阶段3的四张C依赖卡.md) |
| J2-2 资产读取与试卷删除收口 | 证据 `evidence/2026-10-05-J2-2-{asset-reads,candidate-review-cache,paper-deletion}/` |
| J2-3 组卷网候选写路径 | 证据 `evidence/2026-10-05-J2-3-zjw-candidate{,-red}/`；MinerU 候选仍按范围拒绝 |
| J3-1a～n 模型中心 | 逐切片报告 `reports/2026-10-0{5,6}-J3-1{a..n}-*.md`（Fernet 前置、提供方与绑定共 17 条路由） |
| J3-2a～c 用量与费用 | `reports/2026-10-06-J3-2{a,b,c}-*.md`（定价、用量任务明细、用量总览与任务明细） |
| J3-3a～h 组卷网 RPC | `reports/2026-10-06-J3-3{a..h}-*.md`；证据 `evidence/2026-10-06-J3-3{a..h}-*/` |
| S2-08 标准 PDF/题图/候选图与区域材料工作 | 静态资产与区域材料已有成果均保留，只暂停范围外未完成工作；未提交改动由原会话交接，不删除或混入本次提交 |
| 旧 S2-09 A26/B12 全覆盖与四项向量异步依赖 | 替换为 J2 的保留业务验收；不再等待向量刷新和全部区域入口 |
| 旧 S3/S4/S5 | 以重写文件为准；不要求 C24/六任务/R18、双向切换和长期双维护全部完成 |

当前源码比阶段0的 80 接口清单多出识别实验、来源图、用量与定价等入口。J2-1 在原[接口清单](阶段0-清单/01-接口盘点与双实现归属.md)核对相关入口，分别记录完成度、本期支持范围及真实阻塞；不另造第二份永久清单，不用端点比例作为业务完成率。

## 3. 执行与提交规则

1. 一次推进一个能独立验收的切片，依次写断言、实现、复测、检查最终 diff、记录实际证据并提交，不长期堆“代码完成但未对照”的半成品。
2. 正式范围只引用总计划；新增产品选择、费用策略或数据语义不能由实现者猜测。下一切片开始时才补齐它需要的精确契约，不重新铺开整套大计划。
   对已完成且验证通过的部分仅复用证据及必要回归，不重复实现；每项依赖修改须列具体失败证据和最小影响范围，无阻塞不改代码。不统一停用暂缓功能，也不承诺其切换后完整可用。
3. 旧基线不直接改写为新行为。新范围引起的必要契约变化记录原因；相关新候选基线须人工审阅批准，暂停能力不用补齐 parity。
4. 权限/持久化/费用/复杂并发实际改动按项目约定最多一轮范围明确的独立评审；修复具体问题后复测，不因阶段名称增加评审轮数。
5. 证据放 `docs/delivery/reports/`，原始日志和临时脚本放会话 scratch；报告写明 revision、夹具、命令、计数、未运行层级。
6. 不改日常 `.env`，不使用日常 PostgreSQL/Redis/storage 跑破坏性样本，不 prune；不提交并行会话的业务代码/夹具。
7. 本次仅改计划；后续业务实现与正式切换分开授权。代码交付所要求的主工作树正常重启不等于 Java 切换。

## 4. 共用验证入口（将来实施时执行）

以下均是待运行的验证命令，不是本次文档改写的通过记录。先按[工具 README](../../../../tools/migration_parity/README.md)和[联调指南](../../../guides/前后端联调测试指南.md)准备专属环境；新 IT 必须先在 runner 登记真实类/夹具，不能依赖零计数成功。

```bash
# 迁移工作树根目录；Python 共享环境按本机 penv 约定，不新建 venv。
export TMPDIR="$PI_SCRATCH_DIR"
export PYTHONDONTWRITEBYTECODE=1
PY="$("$HOME/.local/bin/penv" --path)"
unset DOCKER_CONTEXT
export DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"

(cd backend-java && ./mvnw -B -ntp verify)
"$PY" -S -m unittest discover -s tools/migration_parity/tests -v
(cd frontend && npm run lint && npx tsc --noEmit && npm run test && npm run build)
```

- 真实 PG/RPC 用 `tools/migration_parity/test_environment.py` 的专属 runtime 与切片实际 IT 类执行；模板见各阶段，不直接对日常 DSN 运行。
- HTTP 对照复用 `tools/migration_parity/run_suite.sh` / `tools/migration_parity/parity.py`；按保留用例先 record/selfcheck，批准后 compare。已有只声明 Python target 的 scope 不能假称整套 Java suite 已通过。
- 真组卷网站点、私有 Cookie 和付费模型另获授权；先用固定来源样本/本机模型替身取得确定性链路证据，最终外部实测单独记录。
- 前端改动前读当前安装 Next.js 的对应指南；每个可独立验收的前端切片遵循项目本地提交要求。

## 5. 本次计划改写的历史导航

[阶段0清单](阶段0-清单/README.md)保留 schema、接口、协议与样本参考；[阶段1计划](2026-09-29-阶段1-Java基座与最小RPC实施计划.md)保留已交付过程。它们的旧“全范围、运行模式、后续阶段”条款不能覆盖新总计划。阶段2～5的旧正文折叠为历史参考，保留适用的契约和交付记录；执行仅以折叠区之前的现行 J2/J3/J4 步骤为准，不执行旧任务勾选和旧放行条件。
