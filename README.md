<div align="center">

<img src="./logo.jpeg" alt="LunaeAI logo" width="128" />

# LunaeAI

**本地优先的多智能体桌面工作台**

把复杂工作拆给多个智能体并行完成；模型、数据与工具链都留在你手里。

<p>
  <img alt="Node.js 18+" src="https://img.shields.io/badge/Node.js-18%2B-339933?logo=node.js&logoColor=white" />
  <img alt="React 18" src="https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=white" />
  <img alt="TypeScript 5" src="https://img.shields.io/badge/TypeScript-5-3178C6?logo=typescript&logoColor=white" />
  <img alt="Electron 33" src="https://img.shields.io/badge/Electron-33-47848F?logo=electron&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-backend-009485?logo=fastapi&logoColor=white" />
  <img alt="CAMEL-AI" src="https://img.shields.io/badge/Powered%20by-CAMEL--AI-4C19E8" />
</p>

[快速开始](#快速开始) · [架构](#架构) · [命令速查](#命令速查) · [文档](#文档)

</div>

---

## 概览

LunaeAI 基于 Eigent 开源项目构建，面向桌面端与 Web 端提供多智能体协作能力。你可以在一个 Space 中创建多个 Session，把任务分配给单智能体或智能体团队，并通过内置浏览器、终端、文件系统与 MCP 工具完成端到端执行。

产品层级遵循 **Space → Session → Task**：界面使用 Session 作为用户可见的会话实体；后端与 API 中保留既有 `Project` 标识，二者映射见 [产品术语约定](./docs/product-terminology.md)。

| 能力              | 说明                                                           |
| ----------------- | -------------------------------------------------------------- |
| 单智能体协作      | 为明确任务启动一个专注智能体，边研究、写作、调试边执行操作。   |
| 多智能体工作流    | 多个专业智能体拆分工作、并行协作，共同完成多步骤流程。         |
| 内置工具箱        | 浏览器、终端、文件系统、MCP 与技能集成，覆盖真实桌面工作场景。 |
| 本地闭环          | 本地 API + PostgreSQL 保存账号、模型配置、工具配置与聊天历史。 |
| 模型无关          | 通过本地 Provider 配置接入已有模型服务，不被单一供应商锁定。   |
| 桌面与 Web 双形态 | Electron 桌面应用与 Vite Web 开发模式共用同一套 React 前端。   |

## 快速开始

本节演示一套**完全本地闭环**的开发环境：Agent Brain、本地 API/数据库、Web UI 分别运行在三个终端。

### 前置要求

- Node.js `>=18 <23` 与 npm
- [`uv`](https://docs.astral.sh/uv/) Python 包管理器
- Python `3.11.x`（backend Brain）与 `3.12.x`（server，非 Docker 直跑时）
- Docker；macOS 上可使用 Colima

### 1. 启动 Agent Brain（终端 1）

```bash
cd backend
unset EIGENT_LOCAL_CONTROL_CAPABILITY
EIGENT_LOCAL_BROWSER_AUTH=1 EIGENT_LOCAL_BROWSER_AUTOPAIR=1 uv run python main.py
```

启用 autopair 后，开发服务器会从 `~/.eigent/local-control-token` 读取配对令牌，无需手动操作。如果日志提示手动配对，则打开日志中带 `?localControlToken=...` 的地址。

Brain 默认监听 `http://localhost:5001`；健康检查路径为 `/health`。

### 2. 启动本地 API 与数据库（终端 2）

```bash
# macOS：每次开机启动一次 Docker 虚拟机
colima start

cd server
cp .env.example .env  # 首次克隆时执行
docker compose up -d

curl -f http://localhost:3001/health && echo "Local API OK"
```

- 本地 API：`http://localhost:3001`，Swagger 文档在 `/docs`
- PostgreSQL：本机 `5432` → 容器 `5432`
- 数据库卷：`server_postgres_data`

### 3. 启动 Web UI（终端 3）

在项目根目录准备 `.env.development`：

```bash
VITE_BASE_URL=/api
SERVER_URL=http://localhost:3001
VITE_PROXY_URL=http://localhost:3001
VITE_USE_LOCAL_PROXY=true
```

然后安装依赖并启动：

```bash
npm install
npm run dev:web
```

打开 <http://localhost:5173>。前端通过 `/api` 代理访问本地 API，Brain 请求默认指向 `http://localhost:5001`。

> 提示：如果改用 Electron 桌面模式，运行 `npm run dev`。生产构建的 Web 静态资源使用 `npm run build:web`。

## 架构

```mermaid
flowchart LR
  UI["Web UI<br/>localhost:5173"] -->|"/api 代理"| API["Local API<br/>localhost:3001"]
  API --> DB[("PostgreSQL<br/>localhost:5432")]
  UI -->|"Brain API :5001"| Brain["Agent Brain<br/>FastAPI + CAMEL"]
  Brain --> Tools["Browser / Terminal<br/>Filesystem / MCP"]
  Brain --> WS["~/.eigent/workspace"]
```

| 目录          | 职责                                                               |
| ------------- | ------------------------------------------------------------------ |
| `src/`        | React 渲染进程：Space、Session、Task、设置、工作流与共享 UI 组件。 |
| `electron/`   | Electron 主进程、窗口、IPC、更新与本地文件访问。                   |
| `backend/`    | Agent Brain：FastAPI + CAMEL-AI，负责智能体执行与工具调用。        |
| `server/`     | 本地下放服务：FastAPI + PostgreSQL + Alembic，保存账号与业务数据。 |
| `mcp-market/` | MCP 服务清单与市场资源。                                           |
| `scripts/`    | 构建、依赖修复、i18n 与设计系统校验脚本。                          |
| `docs/`       | 设计规范与产品术语约定。                                           |

## 命令速查

| 命令                          | 用途                                       |
| ----------------------------- | ------------------------------------------ |
| `npm install`                 | 安装前端依赖                               |
| `npm run dev`                 | 启动 Electron 桌面开发模式                 |
| `npm run dev:web`             | 启动 Web 开发模式（端口 5173）             |
| `npm run build:web`           | 构建 Web 静态资源                          |
| `npm run build:mac`           | 构建 macOS 安装包                          |
| `npm run build:win`           | 构建 Windows 安装包                        |
| `npm run build:linux`         | 构建 Linux 安装包                          |
| `npm run test`                | 运行单元测试                               |
| `npm run type-check`          | TypeScript 类型检查                        |
| `npm run lint`                | ESLint 与设计 token 使用检查               |
| `npm run format:check`        | Prettier 格式检查                          |
| `npm run check:i18n`          | 校验 locale 一致性与源文案使用             |
| `npm run check:design-system` | 校验 Tailwind 4 与设计 token 生成          |
| `npm run release`             | 构建并发布 GitHub Release（需 `GH_TOKEN`） |

日常同步代码：

```bash
git pull
git status
git add .
git commit -m "说明本次修改"
git push
```

## 数据排查

```bash
# 查看 PostgreSQL 容器
docker ps --format '{{.Names}}\t{{.Image}}\t{{.Ports}}' | grep -i postgres

# 进入本地数据库
docker exec -it eigent_postgres psql -U postgres -d eigent
```

## 文档

- [README_CN.md](./README_CN.md)：Eigent 上游中文产品介绍
- [README_original.md](./README_original.md)：上游英文介绍
- [design.md](./docs/design-system/design.md) / [index.html](./docs/design-system/index.html)：设计系统与视觉参考
- [product-terminology.md](./docs/product-terminology.md)：界面文案与后端术语映射
- [backend/README.md](./backend/README.md)：Brain 环境变量与运维说明
- [server/README_CN.md](./server/README_CN.md)：本地下放服务说明


## 许可证

以仓库 [LICENSE](./LICENSE) 文件为准。 LunaeAI 基于 [CAMEL-AI](https://www.camel-ai.org/) 与 Eigent 开源生态构建。
