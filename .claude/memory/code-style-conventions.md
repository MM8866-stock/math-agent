---
name: code-style-conventions
description: 项目代码风格和格式化规范
metadata:
  type: user
---

Math Agent 项目的代码风格约定：

## Python (Backend)

- **格式化工具**: Ruff
- **行长**: 100 字符
- **类型注解**: 必须添加（函数参数和返回值）
- **注释语言**: 
  - Docstring 使用中文
  - 行内注释使用英文
- **异步优先**: 新代码优先使用 async/await
- **测试**: 每个 API 端点至少一个单元测试

## TypeScript (Frontend)

- **格式化工具**: Prettier
- **引号**: 单引号
- **分号**: 不使用
- **行长**: 100 字符
- **组件风格**: 函数组件 + Hooks
- **状态管理**: React 内置状态，避免引入 Redux（除非必要）
- **注释语言**: 中文

## 通用规范

- 复杂业务逻辑必须添加注释
- 避免使用 `console.log`，使用结构化日志
- 提交前运行 linter：
  - Backend: `ruff check app/ tests/`
  - Frontend: `npm run lint`

**Why**: 保持代码库一致性，提高可读性和可维护性

**How to apply**:
- AI 生成代码时自动遵循这些规则
- 提交前运行格式化工具
- Code review 时检查风格一致性

**相关工具**:
- `backend/pyproject.toml` - Ruff 配置
- `frontend/.prettierrc` - Prettier 配置
- `frontend/.eslintrc.json` - ESLint 配置
