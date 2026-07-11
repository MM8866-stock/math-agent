# 组卷网 refresh 草稿自动匹配既有正式题

## Goal

refresh 重新导入同一张卷后，新版本草稿（`source_version=2`）与旧正式题之间没有任何自动关联。当前系统靠审核人在发布时手动走 `publish-to-question` 并显式传入旧 `question_id` 才能"更新既有题"；一旦审核人遗漏或选错，`publish` 会新建一道正式题，导致题库出现重复题。且发布层的 `content_hash` 精确查重在 OCR 文本场景下大概率失效，拦不住这类重复。

本任务在同卷 refresh 场景下，用稳定身份（`source_order`）建立新草稿到旧正式题的自动匹配建议，降低人工出错概率。

## Requirements

### 核心能力

- 同一 `paper_id` 下，当 `source_version=N` 的来源题存在对应的旧版本（`source_version<N`）且旧版本已发布过正式题时，系统能通过 `source_order` 稳定身份自动定位到对应的旧正式题 `question_id`。
- 审核/发布界面在处理 refresh 新草稿时，默认呈现"更新既有正式题 <question_id>"的建议，而不是让审核人从零决定新建还是更新。
- 自动匹配是**建议 + 默认选中**，不是**静默强制**：审核人仍可覆盖（改为新建，或改指向别的正式题）。保留人工最终裁决权，避免自动匹配错误直接写库。

### 匹配键与边界

- 匹配身份使用 `(tenant_id, paper_id, source_order)`——这是来源题层已有的稳定唯一身份，与内容 hash 无关。
- 仅限**同卷 refresh**（同一 `paper_id` 的跨版本）。跨卷、跨来源的题目匹配不在本任务范围（属于 T3 内容查重研究）。
- 旧正式题需处于已发布且未被删除/作废状态才作为匹配候选；若旧题已被下架，退回新建路径并提示。
- 一个 `source_order` 在旧版本对应多个正式题（异常数据）时，不自动选择，标记为"需人工确认"并展示候选列表。

### 数据与追溯

- 自动匹配结果要能追溯：记录"这次发布是基于自动匹配建议 / 人工覆盖"的来源，便于事后审计。
- 复用现有 `link.question_id` 回填与多版本 `zjw-source-history` 机制，不新造一套追溯体系。
- 正式题必须在 `questions` 表中直接保存来源年份，不能仅通过 `source_file_id` 关联 `files.source_year` 间接取得。普通发布和 refresh 更新既有正式题时，都要把来源年份固化到正式题记录中，保证文件元数据后续变化或来源文件切换时，题目年份仍可独立查询和追溯。

## Acceptance Criteria

- [ ] 同卷 refresh 后，v2 草稿在审核界面默认展示"更新既有正式题"建议，且指向正确的旧 `question_id`（按 `source_order` 匹配）。
- [ ] 审核人可一键接受建议完成 `publish-to-question`，也可覆盖为新建或改指向。
- [ ] 旧题已下架/作废时，自动退回新建路径并给出明确提示，不报错、不误绑。
- [ ] 同一 `source_order` 匹配到多个旧正式题时，不自动选择，展示候选并要求人工确认。
- [ ] 发布记录可区分"自动匹配"与"人工覆盖"两种来源。
- [ ] `questions` 表新增并持久化来源年份字段；普通发布和 refresh 更新既有正式题后，正式题记录中的年份与本次发布来源年份一致，不依赖关联文件表才能取得。
- [ ] 新增/修改逻辑有后端测试覆盖：正常匹配、旧题下架退回、多候选歧义、人工覆盖四种路径。
- [ ] 后端门禁通过：`ruff check app/` → `pytest tests/`；涉及模型/迁移则加 `alembic upgrade head`。
- [ ] 前端门禁通过：`npm run lint` → `npm test` → `npm run build`（若涉及审核界面改动）。

## Non-Goals

- 内容/语义级查重（文本归一化、相似度、变式题识别）——属于 T3。
- 跨卷、跨来源的题目去重与匹配。
- 自动**强制**绑定并发布（保留人工裁决权）。

## Notes

- 关键既有事实（来自代码查证）：
  - 来源题唯一键 = `(tenant_id, paper_id, source_version, source_order)`，内容 hash 不参与去重。
  - refresh 新建一批 `source_version+1` 的来源题与草稿，旧版本以 `is_current=false` 保留，不删除。
  - "更新既有题"目前仅靠调用方显式传 `question_id` 走 `publish_draft_to_existing_question`（乐观锁 version 校验）；`content_hash` 只在发布层做完全相同的硬拦截，不做"找既有题"。
  - `zjw-source-history` 端点按 `question_id` join 多版本 link，已支持多版本追溯，本任务应复用。
- 复杂任务：需在 `design/` 分片明确匹配算法、歧义处理、UI 交互契约后再 `task.py start`。
