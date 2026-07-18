# 共享题库平台无关容器运行环境设计

> **状态：已替代（2026-07-18）。**
> **替代设计：**
> [`2026-07-18-question-bank-native-macos-development-design.md`](2026-07-18-question-bank-native-macos-development-design.md)
> 已将全应用容器栈降级为可选集成/交付工具。本文件与对应提交仍作为容器实现历史和
> 数据卷证据保留，不再定义 Mac 日常开发环境。
> **替代范围：** 本设计替代
> `2026-07-17-question-bank-macos-environment-design.md` 中将核心运行环境限定为
> Apple Silicon Mac、使用源码 bind mount 叠加依赖卷以及要求 `backend/.env`
> 始终存在的部分。Mac Docker Desktop 与 launchd 仅保留为可选平台适配层。

## 1. 目标与成熟度

本设计交付一个 V1 可用、以项目清单为事实源、与宿主设备无关的开发和稳定运行
环境。核心运行只要求 Git、Docker Engine 或 Docker Desktop，以及 Docker Compose；
Python、Node、npm、Playwright、PostgreSQL 和 Redis 均由容器提供。POSIX shell、
PowerShell 和 launchd 等控制入口属于薄平台适配层，不能改变核心运行契约。

同一份仓库应可在支持 Docker Compose 的 macOS、Linux 和 Windows/WSL 环境构建，
不包含绝对宿主路径、固定 CPU 架构、Mac IP、WSL IP 或宿主 Python/Node 目录。
Mac 登录恢复继续使用 launchd，但它不进入核心 Compose 契约。

## 2. 环境职责边界

运行环境分为四层：

1. 项目清单：`backend/requirements.txt`、`frontend/package-lock.json` 和
   `scripts/zjw/package-lock.json` 决定依赖。
2. 容器镜像：Dockerfile 安装语言运行时、依赖、浏览器和字体，提供平台隔离。
3. 运行配置：`.env.runtime` 只保存数据库凭据、外部 Token、URL、端口和功能开关。
4. 平台适配：Docker Desktop 启动和 launchd 登录恢复只存在于 Mac 专用脚本与指南。

禁止把宿主 `.venv`、`node_modules`、Python、Node 或 Playwright 浏览器目录挂入容器。
`.env.runtime` 不是依赖管理器，也不得引用宿主工具链路径。

## 3. 镜像内项目布局

容器内使用固定项目根 `/workspace`，保持仓库职责边界：

```text
/workspace/backend/
  requirements.txt
  .venv/
  app/
/workspace/frontend/
  package.json
  package-lock.json
  node_modules/
  src/
/workspace/scripts/zjw/
  package.json
  package-lock.json
  node_modules/
  *.mjs
```

后端镜像拥有 backend 与 ZJW 脚本两个依赖域；前端镜像只拥有 frontend 依赖域。
不得建立共享 `/app/node_modules`，也不得让一个 Node 项目解析另一个项目的依赖。
基础镜像必须使用多架构标签且不固定 `linux/arm64` 或 `linux/amd64`。

Python 虚拟环境位于 `/workspace/backend/.venv`，通过容器 PATH 使用。Node 依赖与
各自 `package.json` 相邻。构建时可通过参数覆盖 PyPI 与 npm registry；仓库提供国内
可用默认值，但不修改宿主 Docker daemon 的镜像仓库或凭据配置。

## 4. 稳定 Compose 契约

`compose.yml` 继续提供 `db`、`redis`、`migrate`、`backend`、`celery` 和
`frontend`。服务依赖、健康检查、迁移先行和回环端口边界保持不变。

PostgreSQL、Redis 和应用存储分别使用项目命名卷。`backend` 与 `celery` 共享应用
存储卷；源码和依赖不使用运行卷。停止命令不得删除任何数据卷。

所有镜像采用 `pull_policy: missing`：已有镜像优先复用，缺失时才拉取。Docker Hub
镜像加速属于 daemon 配置；项目只允许通过非秘密构建参数覆盖镜像引用和包 registry，
不得改写用户全局 Docker 凭据文件。

## 5. 平台无关运行配置

轻量 `runtime-tools` 镜像负责执行 `scripts/runtime_env.py init --runtime
.env.runtime`，宿主机不需要 Python。它可在没有 `backend/.env` 时独立生成数据库
用户、密码、连接 URL、Redis URL 和模型主密钥，并为外部 Token 写入空值。已有值
永不覆盖，文件权限固定为 `0600`，输出只显示键名和状态。

为兼容旧工作区，`--source backend/.env` 保留为可选迁移输入，只复制批准的 Token；
它不是 `start`、`dev` 或 launchd 恢复的必需前置。控制入口通过项目目录 bind mount
让 runtime-tools 原子写入宿主 `.env.runtime`，并在 POSIX 环境映射当前 uid/gid，避免
产生 root 所有文件。Compose 只读取 `.env.runtime`。

## 6. 开发模式与源码同步

开发镜像包含完整项目源码和与 lockfile 一致的依赖。`compose.dev.yml` 不使用源码
bind mount，也不创建 frontend 或 ZJW `node_modules` 卷，而是使用 Compose Watch：

- backend：同步 `backend/app`，由 Uvicorn reload 加载；requirements 变化时重建。
- celery：同步 `backend/app` 后重启 worker；requirements 变化时重建。
- ZJW：同步 `scripts/zjw` 中的脚本；package manifest 或 lockfile 变化时重建后端镜像。
- frontend：同步 `frontend/src`，由 Next.js dev 加载；package manifest、lockfile或
  顶层构建配置变化时重建。

`dev-services.sh dev` 先以 detached 模式构建并启动开发栈，再以前台
`docker compose watch --no-up` 运行同步器。退出 Watch 不删除容器或数据；操作人员
使用统一 `stop` 命令停止服务。launchd 永远只调用稳定 `start`，不运行 Watch。

## 7. 一次性预检与数据迁移

`dev-services.sh doctor` 一次聚合检查 Docker/Compose 版本、引擎可用性、Compose
配置、运行文件权限、必要端口、项目目录访问和镜像构建前置。它返回完整结果后再失败，
避免启动过程中逐项暴露环境缺失；输出不得包含秘密值或完整容器环境。

从旧 `backend/storage` bind 目录切换到命名卷时，提供显式、幂等的迁移命令：仅当
目标卷为空时复制现有文件，复制后比较文件数和总字节数，任何冲突或校验失败都停止，
不删除源目录。数据库和 Redis 现有命名卷原地复用。

开发依赖卷属于旧结构的生成缓存，不迁移业务数据；确认新镜像运行后可由操作人员显式
清理，常规 `stop`、`start` 和 launchd 不自动删除它们。

## 8. 平台适配层

核心 `compose.yml`、`compose.dev.yml`、Dockerfile、runtime-tools 运行配置和 doctor
契约不含 macOS、launchd、systemd 或 WSL 假设。

`scripts/dev-services.sh` 是 macOS、Linux 与 WSL 的 POSIX shell 适配器；其他宿主可
直接使用核心 Compose，或提供等价的薄控制脚本。`scripts/install-macos-launch-agent.sh`
是独立 Mac 适配器，只负责用户级登录恢复、Docker Desktop PATH 和日志路径。Docker
Desktop GUI 许可、文件共享和 Keychain 仍由操作系统管理；项目不得绕过或修改用户
全局安全设置。

其他平台后续可增加独立适配器，但不得修改核心服务拓扑或运行配置格式。

## 9. 失败处理与安全边界

- doctor 失败时不创建或删除容器、卷和运行配置。
- start/dev 只在预检和运行配置成功后构建服务。
- 构建、Compose 展开、日志、测试和报告不得输出 Token、连接串或完整环境对象。
- 端口默认只绑定 `127.0.0.1`；显式局域网前端绑定继续显示管理员旁路风险。
- 稳定模式、开发模式和平台适配器均不得使用 `down -v`、force recreate 数据卷或
  自动清理旧数据。

## 10. 完成定义

1. 全新项目目录只准备 `.env.runtime` 后可构建并启动，不依赖宿主语言环境。
2. 稳定栈六个服务满足健康与依赖契约，停止和恢复后迁移版本与三个数据卷保持。
3. 第一次进入开发模式不创建依赖卷、不发生并发 copy-up，backend、Celery、ZJW 和
   frontend 的源码变化按 Watch 规则生效。
4. lockfile 或 requirements 变化触发镜像重建，容器依赖与项目清单一致。
5. Compose 展开不含绝对宿主路径、固定架构、宿主依赖目录或平台专属命令。
6. doctor 一次输出完整脱敏检查结果；缺失项不会在后续启动阶段逐个出现。
7. Mac LaunchAgent 可恢复稳定栈；卸载适配器不影响容器数据和核心运行命令。
8. 环境契约测试、实际稳定/开发切换、卷保留、端口检查和 Mac 恢复证据写入集成报告。
