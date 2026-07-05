# 组卷网单题渲染 MinerU 导入集成实施计划

## 0. 执行前门禁

本任务当前处于 planning。开始实现前必须满足：

- [ ] 用户已评审并接受 [prd.md](./prd.md) 和 [design.md](./design.md)。
- [ ] 已确认 MVP：默认只做 URL + fixture/fake collector 闭环，浏览器 payload 延后。
- [ ] 运行 `python3 ./.trellis/scripts/task.py start 07-05-zjw-single-question-mineru-import`。
- [ ] 实现前读取 `.trellis/spec/backend/index.md`、`.trellis/spec/frontend/index.md` 和相关 guide。
- [ ] 工作树没有与本任务冲突的未提交改动。

实现期间遵守仓库约定：每完成一个可独立验收的小任务，立即本地提交一次。

## 1. 分阶段交付

### Phase 0: Fixture 和参考样本

目标：先建立不依赖真实网站的测试基线。

交付物：

- [ ] `backend/tests/fixtures/zjw/` 中加入本地 HTML fixture。
- [ ] 至少覆盖：
  - 详情页含多个题块。
  - 细目表含题号、难度系数、知识点、备注。
  - 题干含图片。
  - 答案/解析缺失但题干可用。
  - blocked/login/captcha 报告。
- [ ] 从 `math-tutor` 迁移 URL 校验、详情页正则、难度映射的测试思路。
- [ ] fake collector 输出 `export-report.json`，不访问真实网络。

验收：

- [ ] parser 单元测试能用 fixture 解析至少 50 道来源题。
- [ ] CI 默认不访问真实组卷网页面。

建议提交：

- `新增组卷网导入 fixture 与解析测试基线`

### Phase 1: 数据模型和迁移

目标：建立来源证据表和追溯关系。

交付物：

- [ ] 新增 SQLAlchemy models：
  - `backend/app/models/zjw_source_paper.py`
  - `backend/app/models/zjw_source_question.py`
  - `backend/app/models/zjw_question_render.py`
  - `backend/app/models/zjw_question_draft_link.py`
- [ ] 更新 `backend/app/models/__init__.py`。
- [ ] 新增 Alembic migration：
  - `zjw_source_papers`
  - `zjw_source_questions`
  - `zjw_question_renders`
  - `zjw_question_draft_links`
- [ ] 添加 partial unique constraints 和索引。
- [ ] 添加基础 repository/service query helper。

验收：

- [ ] `alembic upgrade head` 成功。
- [ ] `alembic downgrade -1` 在开发库可执行，且不影响现有核心表。
- [ ] 模型字段、默认值、索引与 [design.md](./design.md) 一致。

建议提交：

- `新增组卷网来源追溯数据模型`

### Phase 2: URL 规则、Collector 和 Parser

目标：完成 URL -> raw HTML -> 来源试卷/来源题。

交付物：

- [ ] 新增模块：
  - `backend/app/services/zjw/url_rules.py`
  - `backend/app/services/zjw/selector_profiles.py`
  - `backend/app/services/zjw/parser.py`
  - `backend/app/services/zjw/collector.py`
- [ ] URL 校验只允许支持域名和 `http/https`。
- [ ] 列表页详情链接识别沿用参考项目验证过的详情页模式。
- [ ] collector 使用 skip list 和 `export-report.json`。
- [ ] parser 支持：
  - 单题容器选择。
  - 题干/答案/解析 HTML 分离。
  - 细目表按题号回填。
  - `dom_hash`、`text_hash`。
  - `quality_flags_json`。
  - 难度系数到 `difficulty_hint` 的转换。

验收：

- [ ] URL validation 单元测试覆盖合法/非法域名。
- [ ] fixture parser 测试覆盖题型、题号、答案、解析、难度、知识点。
- [ ] `0.85 -> 基础`、`0.65 -> 中等`、`0.40 -> 拔高` 有明确测试。
- [ ] 重复详情页默认跳过。

建议提交：

- `实现组卷网页面采集与来源题解析`

### Phase 3: ZJW API 和批次状态

目标：提供后端可调用的 URL 导入和状态查询接口。

交付物：

- [ ] 新增 `backend/app/api/zjw.py` 并在 `backend/app/main.py` 注册。
- [ ] 新增 schemas：
  - URL import request/response。
  - batch detail response。
  - source question preview response。
  - retry request/response。
- [ ] 实现：
  - `POST /api/v1/zjw/imports/urls`
  - `GET /api/v1/zjw/imports/{batch_id}`
  - `GET /api/v1/zjw/questions/{source_question_id}`
  - `POST /api/v1/zjw/questions/{source_question_id}/retry`
- [ ] browser payload endpoint 只保留 schema/契约或明确延期，不作为 MVP 阻塞项。

验收：

- [ ] API tests 使用 fake collector，不访问网络。
- [ ] 业务错误使用现有 `BusinessError` 格式。
- [ ] 批次返回 paper/question/link 状态统计。

建议提交：

- `新增组卷网导入 API 与批次查询`

### Phase 4: 图片本地化和单题渲染

目标：来源题 -> normalized HTML -> PDF/PNG。

交付物：

- [ ] 新增：
  - `backend/app/services/zjw/asset_localizer.py`
  - `backend/app/services/zjw/renderer.py`
- [ ] 远程图片下载到 `storage/zjw/.../assets/`。
- [ ] normalized HTML 保留在来源题目录。
- [ ] Playwright 生成 `question.pdf` 和 `question.png`。
- [ ] PNG 非空像素检查。
- [ ] PDF 可读检查。
- [ ] render hash、pdf hash、png hash 持久化。

验收：

- [ ] fake renderer 集成测试可生成固定 PDF/PNG。
- [ ] 空白 PNG 测试返回 `ZJW_RENDER_BLANK`。
- [ ] 路径越界测试被拒绝。
- [ ] 相同 render hash 不重复创建 render/file。

建议提交：

- `实现组卷网单题渲染产物生成`

### Phase 5: File Bridge 和任务调度

目标：把单题 PDF 接入现有导入任务。

交付物：

- [ ] 新增 `backend/app/services/zjw/file_bridge.py`。
- [ ] 创建/复用 `File`：
  - `file_type=pdf`
  - `storage_path=render.pdf_path`
  - `content_hash=render_hash`
  - `import_batch_id` 指向 ZJW 批次
  - `license_type=reference`
- [ ] 创建/复用 `ProcessingTask`。
- [ ] 创建 active `zjw_question_draft_links`。
- [ ] 调用现有 Celery 导入 pipeline。

验收：

- [ ] 集成测试验证 `File`、`ProcessingTask`、link 三者一致。
- [ ] 重复 bridge 不创建重复任务。
- [ ] task/file 状态能被现有导入中心查询到。

建议提交：

- `接入组卷网单题 File Bridge`

### Phase 6: MinerU 路由和单题草稿生成

目标：复用 MinerU，但绕过通用切题器。

交付物：

- [ ] 新增 `backend/app/services/zjw/draft_builder.py`。
- [ ] 在 split stage 或 dispatcher 中识别 ZJW active link。
- [ ] ZJW 文件走 single-question builder。
- [ ] builder 读取 `full.md`，生成一个 `QuestionDraft`。
- [ ] 答案/解析优先来自来源 HTML。
- [ ] 更新 link 的 `draft_id`、`markdown_hash`、`metadata_snapshot`。

验收：

- [ ] mock MinerU 返回固定 `full.md` 后只创建一个草稿。
- [ ] 测试确认 ZJW 路径不调用通用 LLM splitter。
- [ ] source question 状态进入 `draft_created`。
- [ ] Draft 可被现有审核接口查询。

建议提交：

- `实现组卷网单题草稿构建`

### Phase 7: 分类上下文和审核展示

目标：来源元数据进入审核和分类，但不污染题面。

交付物：

- [ ] 新增 `backend/app/services/zjw/source_label_provider.py`。
- [ ] 分类服务可根据 `draft_id` 读取来源知识点和难度提示。
- [ ] 审核详情接口或新增 ZJW preview API 返回：
  - preview PNG URL
  - 来源题型
  - 难度系数
  - 难度提示
  - 知识点
  - 来源 URL
  - 处理状态
- [ ] 前端审核页展示来源面板。
- [ ] 前端支持单题失败重试入口。

验收：

- [ ] 分类上下文测试确认不会把 `【难度系数】0.85` 当作本地难度注入题面。
- [ ] 审核页能对照 PNG 和 Markdown。
- [ ] 发布后 link 回写 `question_id`。

建议提交：

- `补充组卷网来源审核与分类上下文`

### Phase 8: 端到端验收和清理

目标：完成 MVP 质量门禁和交付说明。

交付物：

- [ ] 完整 fixture E2E：
  - URL import
  - parse
  - render
  - File Bridge
  - mock MinerU
  - one draft
  - review preview
  - publish trace
- [ ] 文档更新：
  - API 示例。
  - 本地手动验证步骤。
  - 真实站点 E2E 限制说明。
- [ ] 若实现中形成新约定，更新 `.trellis/spec/`。

验收：

- [ ] 所有自动化测试通过。
- [ ] 手动 fixture 批次在前端可看见单题 PNG、Markdown 和来源元数据。
- [ ] 真实站点 E2E 仍为人工触发，不进入 CI。

建议提交：

- `完善组卷网导入端到端验证`

## 2. 质量门禁命令

后端改动：

```bash
cd /home/meng/projects/math-agent/backend
ruff check app/
python -m pytest tests/
```

模型/迁移改动额外执行：

```bash
cd /home/meng/projects/math-agent/backend
alembic upgrade head
```

前端改动：

```bash
cd /home/meng/projects/math-agent/frontend
npm run lint
npm test
npm run build
```

跨端联调或导入实测：

```bash
cd /home/meng/projects/math-agent
pwsh.exe -File scripts/start-dev-services.ps1
```

说明：仓库约定开发服务优先走 `scripts/start-dev-services.ps1`。在 WSL 中调用 Windows 脚本前确认确实需要联调服务；普通后端/前端单测不需要启动全套服务。

## 3. 风险文件和注意事项

高风险文件：

- `backend/app/tasks/import_pipeline/dispatcher.py`
- `backend/app/tasks/import_pipeline/split_stage.py`
- `backend/app/tasks/import_pipeline/classify_stage.py`
- `backend/app/services/classification/*`
- `backend/app/api/drafts.py`
- `frontend/src/app/review/page.tsx`
- `frontend/src/lib/api/types.ts`

注意事项：

- 不要为了 ZJW 改坏普通 PDF/DOCX 导入。
- ZJW 单题路径只在检测到 active link 时分流。
- `QuestionDraft` 不新增来源元数据字段，审核页通过 link/API 反查。
- 所有路径写入前做 base-dir containment 校验。
- 所有重试都必须保留 raw HTML 和旧证据。

## 4. 回滚点

可回滚边界：

- Phase 1 后：只新增表和模型，可通过 Alembic downgrade 回滚。
- Phase 3 后：可取消 router 注册，保留数据表。
- Phase 5 后：停止 File Bridge 调度即可阻断新任务，不影响普通文件导入。
- Phase 7 后：可隐藏前端来源面板，后端追溯数据仍保留。

不可直接删除：

- 已发布正式题。
- 现有 `files`、`processing_tasks`、`question_drafts`，除非用户明确选择清理导入批次。

## 5. 实现顺序依赖

```mermaid
flowchart TD
  F["Phase 0 Fixture"] --> M["Phase 1 Models/Migration"]
  M --> P["Phase 2 Collector/Parser"]
  P --> A["Phase 3 API"]
  P --> R["Phase 4 Renderer"]
  R --> B["Phase 5 File Bridge"]
  B --> D["Phase 6 Draft Builder"]
  D --> C["Phase 7 Classification/Review"]
  C --> E["Phase 8 E2E/Docs"]
```

Phase 3 和 Phase 4 可以部分并行探索，但实现合并时必须保证同一时刻只有一个写入者修改代码。

## 6. 规划后待确认

唯一仍需用户确认的产品范围点：

- MVP 是否只做 URL + fixture/fake collector 闭环，浏览器 payload 放第二阶段？

推荐答案：是。先把 URL、来源表、单题渲染、File Bridge、MinerU、草稿审核链路跑通；浏览器 payload 入口在数据模型和 API 上预留，但不阻塞 MVP。
