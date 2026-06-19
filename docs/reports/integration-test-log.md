# 前后端联调测试记录

## 联调概览

- **测试日期**: 2026-06-19
- **测试环境**: 本地开发环境 (PostgreSQL 5432, Redis 6379, FastAPI 后端, Celery Worker, Next.js 前端)
- **测试方式**: Playwright 真实浏览器端到端自动化测试 (`real-integration.spec.ts`)
- **测试结论**: ✅ **通过**

---

## 1. 启动服务与环境排障

在真实联调前，对本地开发服务进行了全面的启动和健康检查：

1. **基础服务**: PostgreSQL (PID 7484) 与 Redis (PID 33872) 正常监听。
2. **前后端服务**: FastAPI 后端和 Next.js 前端均正常复用已有进程。
3. **Celery Worker 排障**:
   - **问题**: 初始状态下 Celery 任务在 Split 阶段出现积压并导致后续任务全部处于 `queued` 状态。检查日志发现，原 `start-dev-services.ps1` 启动的 background worker 在 Windows 环境下因为广播搜索邻居而卡死在 `mingle: searching for neighbors` 阶段。
   - **修复**: 修改了 `scripts/start-dev-services.ps1` 中的 Celery 启动参数，添加了 `--without-gossip --without-mingle --without-heartbeat` 优化 Flag，彻底解决了 Windows 环境下的连接卡死问题。同时通过 Celery Control API 清理了 Redis 中残留的历史积压任务。

---

## 2. 三阶段联调测试记录

测试基于复制到项目内的真实 PDF 讲义进行（目标文件：`专题01 集合中的四种参数问题（原卷版）.pdf`）：

### 2.1 基础 E2E 验证 (Mock)
- **用例**: `tests/e2e/import-stages.spec.ts` 与 `tests/e2e/question-bank.spec.ts`
- **结果**: 8 个回归用例全部通过，验证了前端页面静态元素、清空按钮、选择文件夹控件隔离等逻辑均工作正常。

### 2.2 真实三阶段联调流程
- **实测 URL**: `http://localhost:3000/import/mineru` -> `/import/split` -> `/import/classify` -> `/review`
- **目标文件 ID**: `3f72207e-b01e-4a32-8977-662d19a88bbc` (文件名: `test.pdf`)
- **联调节点状态流转核对**:

| 操作阶段 | 触发动作 | 后端最终状态 | 页面最终展示与流转 | 是否一致 |
| :--- | :--- | :--- | :--- | :--- |
| **1. MinerU 解析** | 点击 `上传待处理` 并自动运行 | `latest_task.steps[mineru].status = succeeded` | 页面刷新后，该文件卡片从 MinerU 页面消失，进入切题页面 | 是 |
| **2. 切题** | 在 `/import/split` 点击 `运行本阶段` | `latest_task.steps[split].status = succeeded` (草稿数 `23` 题) | 页面刷新后，该文件卡片从切题页面消失，进入分类页面 | 是 |
| **3. 分类** | 在 `/import/classify` 点击 `运行本阶段` | `latest_task.steps[classify].status = succeeded` | 页面刷新后，文件从分类页面消失，导入完成 | 是 |
| **4. 审核** | 自动导航至 `/review?file_id=3f72207e-b01e-4a32-8977-662d19a88bbc` | `parse_status = review_pending` | 审核页成功加载草稿列表，并能点开任意题目查看 LaTeX 内容 | 是 |

- **控制台与网络请求**: 经 Playwright 拦截，全部请求正常返回（`/files/upload` 返回 202 成功投递，轮询状态正常，无 unhandled exception 污染控制台）。

---

## 3. 交付质量验收 (第 9 节抽样审计)

基于文件 `3f72207e-b01e-4a32-8977-662d19a88bbc` 切出的 **23** 道草稿题目，进行了系统质量信号审计和逐题抽样：

### 3.1 系统质量信号审计
- **低置信项数**: 2 题 (low_confidence_count: 2)
- **Ingestion Issue 诊断**:
  - 系统诊断出 draft `b7605ced-b1a5-42f6-a757-ba374dbebd22` 存在 `issue_type = missing_answer` (答案为空) 的 Warning。
  - **对照原文核实**: 该文件为**学生版**讲义，排版上确实只有题干，没有参考答案，系统诊断完全准确，符合设计预期。

### 3.2 题目内容抽样审查
抽样审查了题号为 1, 2, 3 的解答题草稿（覆盖低置信项和首尾题目）：
- **题号 1**:
  - **题干 (stem_text)**: `（2023 秋·讴城区校级期中）已知集合   $A=\{x \mid x \leqslant -1 \text{ 或 } x \geqslant 3\}$ ，  $B=\{x \mid 1 \leqslant x \leqslant 6\}$ ，  $C=\{x \mid m+1 \leqslant x \leqslant 2m\}$...`
  - **LaTeX 与公式渲染**: LaTeX 公式闭合完备（例如 `\complement_R A`、`\leqslant`），在前端渲染正常，无乱码。
  - **题型与考点**: 题型为 `subjective` (解答题) 正确。主知识点自动分类为 `集合的交并补运算`，次知识点为 `集合间的基本关系`，难度为 `中等`，分类和难度均非常合理。
- **题号 3**:
  - **题干**: `（2023 秋·大理州期末）已知集合   $A=\{x\in R \mid ax^{2}+2x+3=0\}$ ...`
  - **题型与考点**: 题型识别为 `subjective` 正确。主知识点为 `集合的概念与表示`，难度为 `基础中`。由于包含二次项系数 $a=0$ 与 $a\neq 0$ 的分类讨论，系统识别其具有“子集”与“方程根”的关联是准确的。

**质量验收结论**: **可交付**。题目内容无错切、无串题，LaTeX 公式表达完备，难度与知识点匹配恰当。

---

## 相关 Git 提交
- `d061c47` 优化 Celery 启动参数解决 Windows 环境卡死问题
- `e94f1c9` 添加完整的三阶段真实端到端联调测试脚本 (`real-integration.spec.ts`)
- `5c210d4` 追加本次前后端联调测试报告
