# 组卷网真实站点 E2E 报告模板

> 仅用于人工触发的真实站点 + 真实 MinerU 验收。执行前必须确认：输入 URL 不超过 3 张试卷，`delay_ms >= 5000`，允许产生真实 MinerU 调用费用。

## 1. 执行信息

| 项目 | 记录 |
|---|---|
| 执行时间 | 待填写 |
| 执行人 | 待填写 |
| 环境 | 本地 WSL / 其他 |
| 后端地址 | `http://127.0.0.1:8000` |
| 前端地址 | `http://127.0.0.1:3000` |
| MinerU 模式 | 真实 MinerU |
| 采集延迟 | `delay_ms >= 5000` |

## 2. 输入 URL

| 序号 | 输入 URL | URL 类型 | 预期处理 |
|---|---|---|---|
| 1 | 待填写 | 详情页 / 列表页 | 采集 / 发现详情页 |
| 2 | 可选 | 详情页 / 列表页 | 采集 / 发现详情页 |
| 3 | 可选 | 详情页 / 列表页 | 采集 / 发现详情页 |

## 3. 批次与成本证据

| 字段 | 记录 |
|---|---|
| `batch_id` | 待填写 |
| `paper_id` | 待填写 |
| `file_id` | 待填写 |
| `processing_task_id` | 待填写 |
| `planned_calls` | 待填写 |
| `actual_calls` | 待填写 |
| `reused_calls` | 待填写 |
| 来源题数 | 待填写 |
| 草稿数 | 待填写 |
| 低置信数 | 待填写 |

验收要求：

- `actual_calls` 按试卷计数，不按题目数计数。
- `actual_calls` 只在 MinerU `submit_file()` 返回 `batch_id` 后增加；缺 token 或提交前失败时应保持为 0。
- 若复用历史 PDF/MinerU 结果，只增加 `reused_calls`，不增加本批次 `actual_calls`。
- 单题预览不得触发单题 MinerU。

## 4. 审核页证据

| 检查项 | 结果 |
|---|---|
| 审核页能看到 ZJW 草稿队列 | 待填写 |
| 默认视图未堆满 PNG、元数据、split evidence、raw HTML | 待填写 |
| 来源抽屉可按需查看单题预览 | 待填写 |
| 来源抽屉可按需查看元数据和切题证据 | 待填写 |
| 题目级重试入口不触发 MinerU | 待填写 |

截图或文字证据：

```text
待填写
```

## 5. 发布与来源历史

| 检查项 | 结果 |
|---|---|
| 发布后 `zjw_question_draft_links.question_id` 回写 | 待填写 |
| 如执行 refresh，新旧来源版本 link 均保留 | 待填写 |
| 正式题详情可加载 ZJW 来源历史 | 待填写 |
| 当前来源通过 `is_current_source` 标记 | 待填写 |

来源历史接口证据：

```bash
curl "http://127.0.0.1:8000/api/v1/questions/{question_id}/zjw-source-history"
```

```json
{
  "question_id": "待填写",
  "items": []
}
```

## 6. 异常与阻断

| 类型 | 记录 |
|---|---|
| 是否遇到登录/验证码/付费/访问限制 | 待填写 |
| blocked 输入 URL | 待填写 |
| 失败阶段 | collect / render / mineru / split / draft / classify / 无 |
| 错误码 | 待填写 |
| 是否重试 | 待填写 |

## 7. 结论

结论：

- [ ] 通过：真实站点 URL 到真实 MinerU 每卷一次链路完成。
- [ ] 不通过：原因见异常与阻断。
- [ ] 未执行：缺少 URL、授权或 MinerU 调用确认。

后续动作：

```text
待填写
```
