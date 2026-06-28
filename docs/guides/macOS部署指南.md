# macOS 部署指南

本指南讲清楚如何在 macOS（Apple Silicon / Intel 均适用）上从零把 Math Agent 跑起来。参数含义与 [README 的环境变量参数详解](../../README.md#环境变量参数详解) 一致，这里只把命令换成 macOS / zsh 写法，并补充 Mac 特有的注意事项。

> 项目根目录的一键脚本 `scripts/start-dev-services.ps1` 仅适用于 Windows / PowerShell。macOS 下按本指南手工分步启动，或自行封装 shell 脚本。

## 1. 准备系统依赖

推荐用 [Homebrew](https://brew.sh/) 安装。

```bash
# 安装 Homebrew（已装可跳过）
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# 运行时与服务
brew install python@3.11 node@20 postgresql@16 redis

# python-magic 依赖的 libmagic（必需，否则文件类型检测会报错）
brew install libmagic

# DOCX 转 PDF 兜底用的 LibreOffice（处理 DOCX 时建议安装）
brew install --cask libreoffice
```

各依赖版本要求：

| 依赖 | 版本 | 用途 | 是否必需 |
|------|------|------|----------|
| Python | 3.11+ | 后端 FastAPI + Celery 运行时 | 必需 |
| Node.js | 20+ | 前端 Next.js 构建与运行 | 必需 |
| PostgreSQL | 16+ | 主数据库 | 必需 |
| Redis | 7+ | Celery 队列与结果后端 | 必需 |
| libmagic | — | `python-magic` 文件类型检测 | 必需 |
| MinerU API Token | — | 真实文档解析 | 真实解析时必需 |
| LibreOffice | — | DOCX 兜底转 PDF | 可选 |
| 兼容 OpenAI 协议的 LLM 接口 | — | 切题 / 分类 / 复核 | LLM 流程必需 |

> Apple Silicon 上 Homebrew 默认装在 `/opt/homebrew`，Intel 上是 `/usr/local`。若 `brew` 命令找不到，执行 `eval "$(/opt/homebrew/bin/brew shellenv)"` 并写入 `~/.zprofile`。

## 2. 启动 PostgreSQL 与 Redis

```bash
# 作为后台服务常驻（推荐）
brew services start postgresql@16
brew services start redis

# 创建数据库（库名需与 DATABASE_URL 一致，默认 questionbank）
createdb questionbank
```

验证两者就绪：

```bash
pg_isready          # 期望输出 accepting connections
redis-cli ping      # 期望输出 PONG
```

> Homebrew 安装的 PostgreSQL 默认用当前 macOS 用户名作为超级用户、无密码。若沿用 `.env.example` 里的 `postgres:postgres`，需手动建角色：
> ```bash
> psql postgres -c "CREATE ROLE postgres WITH LOGIN PASSWORD 'postgres' SUPERUSER;"
> ```
> 或直接把 `.env` 里的连接串改成你的 macOS 用户名、去掉密码段，例如：
> `postgresql+asyncpg://$(whoami)@localhost:5432/questionbank`

也可以用 Docker 起依赖（避免污染本机）：

```bash
docker run -d --name math-pg  -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=questionbank -p 5432:5432 postgres:16
docker run -d --name math-redis -p 6379:6379 redis:7
```

## 3. 配置后端环境变量

```bash
cd backend
cp .env.example .env
```

至少确认 / 填写（完整说明见 [README 参数详解](../../README.md#环境变量参数详解)）：

- `DATABASE_URL_ASYNC` / `DATABASE_URL_SYNC`：与第 2 步的库 / 角色一致（注意上面关于 Homebrew 默认用户的说明）。
- `REDIS_URL`：默认 `redis://localhost:6379/0` 即可。
- `MINERU_TOKEN`：真实解析所需，留空则解析阶段不可用。
- `LLM_API_URL` / `LLM_API_KEY`：LLM 能力所需（单模型场景只配这组）。
- `LIBREOFFICE_PATH`：macOS 上一般填 `/Applications/LibreOffice.app/Contents/MacOS/soffice`；留空则尝试从 PATH 查找。
- `JWT_SECRET`：生产环境务必改成随机强密钥。

## 4. 安装后端依赖并初始化数据库

```bash
# 在 backend/ 目录下
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
```

> 若 `pip install` 阶段 `psycopg2-binary` 或 `PyMuPDF` 报编译错误，先确认 Xcode 命令行工具已装：`xcode-select --install`。

## 5. 启动后端与 Celery Worker

```bash
# 终端 A：API 服务
source .venv/bin/activate
uvicorn app.main:app --reload

# 终端 B：异步解析 Worker
source .venv/bin/activate
celery -A app.tasks.celery_app worker --loglevel=info
```

后端健康检查：<http://127.0.0.1:8000/api/v1/health>，返回正常即代表 API 与数据库连接就绪。

> macOS 下 Celery 默认 prefork 池在部分环境会因 `fork()` 安全限制报错或卡住。如遇启动异常，改用 solo 池：
> ```bash
> celery -A app.tasks.celery_app worker --loglevel=info --pool=solo
> ```
> 或在启动前导出 `export OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES`。

## 6. 启动前端

```bash
cd ../frontend
npm ci
npm run dev
```

默认访问地址：<http://127.0.0.1:3000>，前端默认请求 `http://127.0.0.1:8000/api/v1`。
后端不在默认地址时，先设置后端 API 基址：

```bash
export NEXT_PUBLIC_API_BASE_URL="http://127.0.0.1:8000/api/v1"
npm run dev
```

## 7. 验证

打开前端导入页上传一份样例资料，观察任务状态推进；或参考 [前后端联调测试指南](./前后端联调测试指南.md) 做导入三阶段实测。

## 常用测试与检查

### 后端

```bash
cd backend
source .venv/bin/activate
python -m pytest tests/ -v
ruff check app/ tests/
alembic upgrade head
```

### 前端

```bash
cd frontend
npm run lint
npm test
npm run build
npm run test:e2e
```

> Playwright 端到端测试需要前后端服务、数据库和 Redis 可用；真实解析用例还需要可用的 MinerU Token。首次跑 E2E 前执行 `npx playwright install` 安装浏览器。

## macOS 常见问题速查

| 现象 | 可能原因 | 处理 |
|------|----------|------|
| `command not found: brew` | Homebrew 未加入 PATH | `eval "$(/opt/homebrew/bin/brew shellenv)"` 并写入 `~/.zprofile` |
| 连接库报 `role "postgres" does not exist` | Homebrew PG 默认用 macOS 用户名 | 建 `postgres` 角色，或改连接串用 `$(whoami)` |
| `failed to find libmagic` | 未装 libmagic | `brew install libmagic` |
| Celery 启动即崩溃 / 卡住 | macOS `fork()` 安全限制 | 用 `--pool=solo` 或导出 `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` |
| DOCX 解析兜底失败 | 找不到 soffice | 装 LibreOffice 并设 `LIBREOFFICE_PATH=/Applications/LibreOffice.app/Contents/MacOS/soffice` |
| `pip install` 编译报错 | 缺命令行工具 | `xcode-select --install` |
