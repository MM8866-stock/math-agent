# 契约工具测试与复用清单

本目录只验证工具资产和机制，使用 Python 3.11+ 标准库 `unittest`。首批请求与预期的唯一事实源是 [python-smoke.json](../requests/python-smoke.json) 与 [scopes.json](../requests/scopes.json)，不在这里维护第二套生成脚本或业务断言副本。

- [工具入口与运行命令](../README.md)
- [测试优先级、五类重点失败场景及后续文件归属](../../../docs/delivery/plans/2026-09-28-双实现HTTP契约工具实施计划/step1-测试先行/README.md)
- [跨批公共接口与格式](../../../docs/delivery/plans/2026-09-28-双实现HTTP契约工具实施计划/README.md)

## 首批能力的复用来源

源码核对起点：`8d6bd69a53814f88f3f382efc707e02277a051c9`。本轮只读取下列源码，没有执行既有后端测试。

| 能力 / 来源 | 可复用的输入、规则或预期 | 不可直接复用的依赖 / 替换要求 | 真实验证时点 |
|---|---|---|---|
| 共用客户端：[conftest.py](../../../backend/tests/conftest.py) 的 `client` / `unauthenticated_client` | 请求路径、业务断言；匿名请求应被拒绝 | `ASGITransport` 在进程内调用 app，数据库会话被覆盖；`client` 还覆盖管理员身份。不能只改 base_url，必须换成真实 HTTP、已提交的隔离样本与专用 JWT | step2 实现 JWT；step5 准备样本；step6 实测 |
| 健康：[main.py](../../../backend/app/main.py) 的 `health_check` | 无身份健康请求及状态字段 | 不导入 FastAPI/app；本地 `serve` 不冒充此入口 | step6 |
| 鉴权：[dependencies.py](../../../backend/app/api/dependencies.py)、[security.py](../../../backend/app/utils/security.py) | 缺失 / 过期身份、普通用户访问管理员入口的错误；保留业务错误码与已声明的消息 | 只在用例中声明 `none` / `expired` / `user` / `admin`，不固化令牌，不覆盖身份，不使用 `AUTH_BYPASS_FOR_TEST` | step2 单测；step6 真实 401/403 |
| 详情与空值：[test_paper_api.py](../../../backend/tests/test_paper_api.py) 的详情/来源测试；[queries.py](../../../backend/app/services/papers/queries.py) 的 `serialize_paper` | 标题、ID、版本、来源与 null 的业务含义 | 不搬运 ORM 对象、随机 UUID 或 `_make_paper` 创建的导入历史；改用固定 P1/P2 样本 | step6 |
| 空列表：[papers.py](../../../backend/app/api/papers.py) 与 [queries.py](../../../backend/app/services/papers/queries.py) 的 `list_papers` | 分页默认值；仅 `current_result_job_id` 非空的记录进入列表 | 原 `_make_paper` 会制造成功导入，不能用于本批空列表；人工样本不创建导入历史或题目关联 | step5 入库/读回；step6 HTTP |
| 不存在与错误形状：[queries.py](../../../backend/app/services/papers/queries.py) 的 `paper_or_404`；[errors.py](../../../backend/app/utils/errors.py) 的 `error_response` | 资源不存在错误；缺失 `details` 不等于 null，`request_id` 可为 null | 不替服务补字段、不提前生成已批准错误响应 | step6 |
| PDF：[test_paper_api.py](../../../backend/tests/test_paper_api.py) 的 `test_paper_standard_pdf_streams_only_the_associated_file`；[papers.py](../../../backend/app/api/papers.py) | 文件关联、原始字节、MIME 和下载响应头 | 不搬运 `monkeypatch`、后端 settings 或临时 ORM 文件记录；改用固定 PDF 生成器及隔离 storage | step1 资产；step5 文件准备；step6 下载 |
| 编辑/冲突：[test_paper_api.py](../../../backend/tests/test_paper_api.py) 的更新和陈旧版本测试；[editing.py](../../../backend/app/services/papers/editing.py) | PATCH 字段名为 `version`，编辑后版本递增；陈旧版本被拒绝并再读取验证标题/版本未变 | 不复用 Python 会话对象；固定为 before → patch → read → conflict → unchanged 工作流，每个独立用例先恢复样本 | step4 机制；step6 真实工作流 |

## 保留但不移入首批的测试

- [test_review_text.py](../../../backend/tests/test_review_text.py) 直接调用 Python 函数：选项顺序、Markdown/LaTeX 原文规则可在相应业务阶段提取；原测试保留，不宣称已验证 Java。本批不复制真实题目文本。
- `test_paper_api.py` 中的查询筛选、题目关联、处理历史、审计以及 PDF 路径越界等场景不计入本批十用例覆盖。
- PDF 处理、识别、切题、导入专属测试继续保留在 Python；Java/gRPC 接入验证留给后续 R 阶段。
- 不修改、删除或自动执行 `backend/tests/`；也不机械翻译这些测试为 Java 测试。

## 当前测试与证据边界

| 文件 | 当前观察边界 | 不能证明 |
|---|---|---|
| `test_support.py` | 深拷贝互不污染；本地 HTTP 可响应；正常和异常退出都释放监听 | 真实业务后端、JWT、工具 HTTP 执行器已可用 |
| `test_seed.py` | PDF 与人工样本确定性；游标替身验证参数化写入、回滚/文件清理、空库和实际行/控制字段/PDF 读回指纹 | 已向真实隔离库入库、实际 Docker storage 或真实业务 PDF 下载 |
| `test_cases.py` | 十个用例/范围、身份声明、样本关联、PDF 预期与编辑冲突步骤的资产一致性；全部用例经过严格 schema 与规范化 | 真实 401/403/409、执行器或 Java 已通过 |
| `test_format.py` | 精确 JSON/重复键/大小深度数字限额、有限 schema、闭合控制结构、变量与轮询配置；schema 产物字节一致 | 已发请求、已按规则比较响应或执行轮询 |
| `test_security.py` | 独立 HMAC 核对固定身份与负例令牌；嵌套/URL/Issue/二进制秘密扫描；排它、0600 与原子写入 | 真实服务接受 JWT、真实鉴权状态码、基线已批准 |
| `test_cli.py` | 静态 help、安全出口、合成票据 + 自建回环 record/selfcheck/compare；断言、规则零命中、漏执行、指纹/单次消费、敏感响应与报告截断 | 真实业务已通过、票据证据真实或基线已获人工批准 |
| `test_http.py` | 自建回环服务：同源路径/头控制、302 不跟随、POST 单发、绝对 deadline、请求响应限额、完整性、上传解析及文件边界、连接释放 | 真实业务 HTTP/JWT、HTTPS 真实证书链、外部供应商或真实 8 MiB 文件 |
| `test_compare.py` | 内存响应：路径语法、独立断言、四模式、精确数值与原文、missing/null、规则保形保类型、侧别、时间/容差、冲突/零命中、路径命中计数 | 基线已批准、alias 捕获关系/工作流已实现、Java 契约通过 |
| `test_workflow.py` | 纯内存写读链、变量类型、UUID 关联、重复捕获/错误引用、可控时钟轮询顺序/必达点/预算 | 真实后端工作流及业务暂停点已验证 |
| `test_records.py` | 合成票据严格绑定/有效期/准备号/证据哈希、锁内并发单次消费、`.active` 完成与路径防护、候选不覆盖及基线身份检查 | 实际库读回、真实进程崩溃恢复或正式审批真实性 |
| `test_runtime.py` | 0600 控制文件、无链接目录/锁、非阻塞互斥、PID 启动身份 | 跨主机锁或真实 Docker 生命周期 |
| `test_environment.py` | 内存 Docker 替身验证 project/资源 ID/双标签、重置顺序、失败无票据、active/abandon/destroy 拦截 | 实际 Compose 配置、镜像构建、数据库迁移、真实资源清理 |

step5 静态与模拟检查的最终结果见[隔离环境实施记录](../../../docs/delivery/reports/2026-09-28-双实现HTTP契约隔离环境实施记录.md)。step4 的 185 项与评审修复见[工作流与基线实施记录](../../../docs/delivery/reports/2026-09-28-双实现HTTP契约工作流与基线实施记录.md)；不使用 `skip` / `expectedFailure` 掩盖缺失实现。本地回环和模拟 Docker 不算业务或真实资源验收。
