# macOS 部署指南

Math Agent 在当前 Mac 上统一采用 Docker Desktop + Docker Compose 运行，用户级
LaunchAgent 负责登录后的稳定栈恢复。宿主机需要 Python 3.11+ 执行运行配置
初始化；Node、PostgreSQL、Redis、Playwright、`libmagic` 和应用依赖均在容器内。

## 快速启动

1. 安装并打开 Docker Desktop，完成首次许可与系统授权。
2. 安装 Python 3.11+。
3. 允许 Docker Desktop 访问仓库所在的 Documents 目录。
4. 准备本机 `backend/.env`。
5. 在仓库根目录执行：

```bash
python3 --version
docker version
docker compose version
./scripts/dev-services.sh start
./scripts/dev-services.sh status
```

访问 <http://127.0.0.1:3000>，并用下列命令核对后端：

```bash
curl --fail http://127.0.0.1:8000/api/v1/health
```

开发模式、日志和停止命令：

```bash
./scripts/dev-services.sh dev
./scripts/dev-services.sh logs
./scripts/dev-services.sh stop
```

`stop` 保留 PostgreSQL/Redis 命名卷与 `backend/storage`，不得改用
`docker compose down -v`。

## 登录恢复

```bash
./scripts/install-macos-launch-agent.sh --print-plist | plutil -lint -
./scripts/install-macos-launch-agent.sh install
./scripts/install-macos-launch-agent.sh status
```

LaunchAgent 只请求 Docker Desktop 启动并有界等待，不会绕过 GUI 许可或 macOS
隐私权限。完整的运行配置、局域网边界、日志、卸载和排错说明见
[Mac Docker Compose 运行指南](./Mac-Docker-Compose运行指南.md)。

## 测试与联调

自动化命令以 [CI 工作流](../../.github/workflows/ci.yml) 为准；真实导入与页面验收
遵循[前后端联调测试指南](./前后端联调测试指南.md)。真实 MinerU、模型和组卷网
调用需要单独配置与授权，不属于环境启动检查。
