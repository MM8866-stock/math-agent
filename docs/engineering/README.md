# 工程文档

本目录保存长期有效的工程事实源，按子目录分三类：

| 子目录 | 内容 | 索引 |
|---|---|---|
| `standards/` | 后端、前端、文档与安全规范 | [规范索引](standards/README.md) |
| `architecture/` | 系统架构总览、模块级实现参考、架构快照与评审素材 | [README](architecture/README.md) |
| `decisions/` | 架构决策记录（ADR） | [架构决策记录](decisions/架构决策记录.md) |

- 本目录顶层的 [`safe-http-convergence.md`](safe-http-convergence.md)：跨模块的出站网络信任边界约定（`safe_http` 与模型服务两条路径策略不同，不得混用）。
- 这些文档属于参考型，不带日期、长期原位维护；改名或搬迁前先确认并更新全部引用，见[文档规范](standards/docs-guidelines.md)。
- 描述现状的文档必须对应当前代码；专题设计与方案不放这里，放 `../delivery/specs/`。
