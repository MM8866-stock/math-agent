# 质量规范

> 静态检查与构建门禁定义在 `frontend/eslint.config.mjs`、`frontend/tsconfig.json`、`frontend/package.json` 与 `.github/workflows/ci.yml`；本文仅保留工具无法替代的验证纪律与界面审查要点。

## 机械门禁与验证命令

前端改动须在 Node `>= 24` 下通过完整门禁（与 CI 一致）：

```bash
npm run lint        # eslint --max-warnings=0（含 Next/React Hooks/a11y/TS 规则与基线）
npm run typecheck   # next typegen && tsc --noEmit（strict: true）
npm run test        # Vitest 单测
npm run build       # next build && 客户端构建产物隔离检查（assert-client-bundle.mjs）
```

- 禁止通过无说明的宽泛 `eslint-disable`、放宽 `tsconfig.json` 或跳过构建检查来掩盖错误。
- 前端目录工作遵守根 `AGENTS.md`：编码前先查 `frontend/node_modules/next/dist/docs/` 对应版本文档，每完成一个可独立验收的小任务立即本地 `git commit`。

## 工具覆盖不到的界面审查要点

- 交互流程是否完整覆盖加载、空结果、错误、成功与防重复提交（禁用）状态？
- 请求失败是否经 `toErrorView` 等映射给出可行动的中文提示，无原始异常泄漏？
- 轮询是否复用 `usePolling` 并在终态停止，快速切换/搜索是否用 `useLatestRequest` 防止旧响应覆盖？
- 是否复用现有 `src/lib/api/`、`src/lib/view-models/`、共享组件与 Tailwind 方案，未擅自引入重复状态库或样式体系？
