<div align="center">

<picture>  
  <source media="(prefers-color-scheme: dark)" srcset="./assets/banner-dark.png">  
  <source media="(prefers-color-scheme: light)" srcset="./assets/banner-light.png">  
  <img src="./assets/banner-light.png" alt="LunaeAI banner" width="100%">  
</picture>

### lunaeai

一个本地优先的多智能体桌面工作台 · 13 个工作面 · Space → Session → Task 三层结构 · 单智能体与智能体团队 · MCP + 技能 · 模型无关

![version](https://img.shields.io/badge/version-1.0.7-blue)

![license](https://img.shields.io/badge/license-Apache--2.0-green)

![platform](https://img.shields.io/badge/platform-Electron%20%2B%20Web-4C19E8)

![node](https://img.shields.io/badge/node-18--22-339933?logo=node.js\&logoColor=white)

[设计系统](./docs/design-system/design.md) · [产品术语](./docs/product-terminology.md) · [后端说明](./backend/README.md) · [本地服务](./server/README_CN.md)

</div>

## 这是什么？

`lunaeai` 是一个开箱即用的多智能体工作台，基于 [Eigent](https://github.com/eigent-ai/eigent) 开源项目二次开发。装上之后，模型不再只是一个聊天窗口——它拿到工具、文件、终端、浏览器，以及一套组织结构，可以在你自己的机器上把一件事从头做完。

它不是一个巨大的提示词，也不是一套写死的流程图。它给模型一个工作环境，判断留给模型。

四层叠起来：

- **组织** —— Space / Session / Task：一块工作域、一次会话、一个可交付的任务。
- **执行** —— 一个明确的任务交给一个专注的智能体；任务太大，就拉一支团队分工并行。
- **扩展** —— MCP 服务与技能注册进同一个工具池，按需加载，按需展开。
- **治理** —— 权限边界、上下文压缩、记忆沉淀、定时触发、本地闭环。

所有能力都围着同一个循环转：模型决定下一步，工作台负责执行。

## 快速开始

### 先决条件

- Node.js 18–22、npm
- [`uv`](https://docs.astral.sh/uv/)：Agent Brain 的 Python 运行时
- Docker：本地 API 与 PostgreSQL。macOS 上可以用 Colima，先 `colima start`

> **克隆之后必做的一步**：前端的所有地址都来自 `.env.*`。仓库里只有模板，没有真文件。
> 漏了这一步，界面照样能打开，但每个 `/api/*` 请求都会被打回 5173 自己身上（返回 index.html），
> 表现为登录没反应、Space 列表空白——控制台不会提示你缺一个 env 文件。

### 方式 A —— 桌面模式（推荐）

```bash
# 1) 前端环境变量（首次，且只需一次）
cp .env.development.example .env.development

# 2) 本地 API + PostgreSQL（终端 A；首次要 --build，十分钟起步）
cd server
cp .env.example .env
docker compose up -d --build
curl -f http://localhost:3001/health

# 3) 前端与桌面窗口（终端 B）
cd ..
npm install
npm run dev
```

Electron 只负责窗口和 Agent Brain，**不会替你拉起 `:3001` 的 API**，所以第 2 步必须自己起。

首次打开要注册一个本地账号（`server/.env` 默认 `AUTH_MODE=account`）。单机自用可以把它改成
`AUTH_MODE=local`，改后走自动登录、不出现登录页。

登录后到 **Settings → Models** 填一个模型 API Key，否则任务无法执行。

### 方式 B —— Web 模式

```bash
cp .env.development.example .env.development   # 首次
npm install
npm run dev:web        # http://localhost:5173
npm run build:web      # 生产构建，见下方说明
```

适合调界面、做二次开发、在浏览器里验证交互。Web 模式同样不会拉起 Agent Brain，需要另开一个终端执行「本地闭环」里的终端 1。

> `npm run build:web` 之前先 `cp .env.production.example .env.production` 并填真实地址：`VITE_USE_LOCAL_PROXY` 必须为 `false`，`VITE_BASE_URL` 必须是可公网访问的 `https` 地址。构建本身不会报错——配错的结果是运行时空屏，控制台抛 `VITE_BASE_URL or VITE_PROXY_URL not configured`。

### 两种方式各给你什么

| 路径          | 桌面窗口 | Web 界面 | 本地闭环          | 打包分发               |
| ----------- | ---- | ------ | ------------- | ------------------ |
| A —— 桌面模式   | ✅    | ✅      | ✅ 需先起 server | ✅ electron-builder |
| B —— Web 模式 | ❌    | ✅      | ✅ 需先起 server | ❌                  |

## 本地闭环

Web 模式默认走本地闭环：前端通过 `/api` 代理访问本地 API（`:3001`），Agent Brain 运行在 `:5001`，业务数据保存在本地 PostgreSQL。

```bash
# 终端 1 —— Agent Brain
cd backend
unset EIGENT_LOCAL_CONTROL_CAPABILITY
EIGENT_LOCAL_BROWSER_AUTH=1 EIGENT_LOCAL_BROWSER_AUTOPAIR=1 uv run python main.py

# 终端 2 —— 本地 API 与数据库
cd server
cp .env.example .env        # 首次运行
docker compose up -d
curl -f http://localhost:3001/health

# 终端 3 —— 前端
cp .env.development.example .env.development   # 首次运行
npm run dev:web
```

> 启用 autopair 后，开发服务器从 `~/.eigent/local-control-token` 读取配对令牌。macOS 上 Docker 未运行就先 `colima start`。本地 API 的 Swagger 文档在 `http://localhost:3001/docs`。

## 工作台里有什么

13 个工作面，覆盖从「活放哪」到「谁来干」再到「怎么收尾」：

| 类别 | # | 内容                 |
| -- | - | ------------------ |
| 组织 | 3 | Space、Session、Task |
| 执行 | 2 | 单智能体、智能体团队         |
| 扩展 | 2 | MCP 工具路由、技能按需加载    |
| 治理 | 4 | 权限、上下文、记忆、定时自动化    |
| 底座 | 2 | 本地闭环、模型无关          |

每个工作面配一句箴言，也对应一处真实代码：

| 工作面     | 箴言              | 入口                                                            |
| ------- | --------------- | ------------------------------------------------------------- |
| Space   | 先有空间，再有工作       | `src/components/SpaceSidebar`、`src/store/spaceStore.ts`       |
| Session | 一次会话，一件正事       | `src/components/Session`、`src/store/projectStore.ts`          |
| Task    | 目标写成任务，才谈得上交付   | `src/components/TaskState`、`taskId`                           |
| 单智能体    | 明确的任务交给专注的智能体   | `backend/app/agent`、`run_runtime`                             |
| 智能体团队   | 任务太大，就让队友分工     | `src/components/WorkforceMenu`、`backend/app/remote_sub_agent` |
| MCP     | 能力不够，就插进来       | `mcp-market/`、工具注册与分发                                         |
| 技能      | 知识按需加载，不要预先塞满   | `src/components/AddWorker`、`src/store/skillsStore.ts`         |
| 权限      | 先划边界，再给自由       | `backend/app/permission_policy`、`run_policy.py`               |
| 上下文     | 上下文总会满，要留出腾挪的地方 | `backend/app/lightweight_memory`                              |
| 记忆      | 记住重要的，忘掉无关的     | `backend/app/memory`                                          |
| 自动化     | 到点就动手，不必等人踢一脚   | `src/store/triggerTaskStore.ts`                               |
| 本地闭环    | 数据留在本机，钥匙在你手里   | `server/`、`server/docker-compose.yml`                         |
| 模型无关    | 换模型不该换工作方式      | `backend/app/model`、`docs/model-capabilities.md`              |

## 它怎么工作

一个循环，恒定的。工具、知识、权限在变。

```text
                    智能体主循环
                    ============

    用户 --> messages[] --> LLM --> response
                                    |
                            [ 有工具调用？ ]
                                    |
                    +---------------+-----------------------+
                   是                                      否
                    |                                       |
           执行工具 / 追加结果                          返回文本
                    |
                    +--> 写回 messages[]，进入下一轮

    模型决定什么时候调用工具、什么时候停下。
    代码只负责执行模型要求的事。
    工作台负责的，是这个循环之外的一切。
```

```python
# 示意：工作台围着这个循环搭建。真实实现见 backend/app/agent
def agent_loop(messages, tools, run):
    while True:
        response = model.complete(messages=messages, tools=tools)

        if not response.tool_calls:
            return response.text

        for call in response.tool_calls:
            if not run.permissions.allow(call):        # 权限：先划边界
                messages.append(tool_error(call, "denied"))
                continue
            result = run.tools.dispatch(call)          # 工具：统一分发
            messages.append(tool_result(call, result))

        messages = run.context.fit(messages)           # 上下文：总会满
```

工作台围着这个循环做的，是四件事：给工具（`backend/app/hands`）、管上下文（`backend/app/lightweight_memory`）、守边界（`backend/app/permission_policy`）、留痕迹（`backend/app/run_journal`）。

**智能体 = 模型 + 一套通用的运行环境。** 循环属于智能体，机制属于工作台。

## 适用范围

**适合**

- 本地或私有化部署，数据不愿出机器
- 跨工具、多步骤、需要中途审批的任务
- 想换模型就换模型，不被单一供应商锁死
- 二次开发：改界面、加工具、接内部系统

**不适合（有意为之，不是缺口）**

- 纯云端多人协作 SaaS —— 这是本地优先的桌面产品，团队协作不是它的强项
- 毫秒级并发的服务端批处理 —— 单机工作台不是任务队列
- 拖拽式固定流程编排 —— LunaeAI 刻意不提供写死的流程图，判断交给模型

## 项目结构

```text
eigent-main/
  assets/                  # README 横幅与图标
  src/
    pages/                 # Home、Workspace、SessionWindow、Settings
    components/            # SpaceSidebar、Session、ChatBox、WorkforceMenu、Terminal…
    store/                 # 空间、会话、任务、触发器、技能等状态
    style/tokens/          # 语义 token（生成文件不要手改）
  backend/                 # Agent Brain：FastAPI + CAMEL-AI
    app/agent/             # 智能体执行
    app/hands/             # 工具与行动接口
    app/memory/            # 记忆
    app/permission_policy/ # 权限
    app/workspace_runtime/ # 工作区运行时
  server/                  # 本地 API 与数据库（PostgreSQL）
  electron/                # 桌面壳
  mcp-market/              # MCP 服务资源
  docs/                    # 设计系统、产品术语、模型能力
```

## 质量与约定

界面改动前必须完整阅读 [design.md](./docs/design-system/design.md)，并以 [index.html](./docs/design-system/index.html) 作为视觉参照。语义 token 与组件轴以 `src/style/tokens`、`src/style/generated` 和 `src/components/ui` 为准，不要手改生成文件。

措辞改动遵循 [product-terminology.md](./docs/product-terminology.md)：可见文案可以改，序列化标识、API 字段、路由值不能改。Session 在前端叫 Session，后端仍然叫 `Project`——这是刻意的边界，不是遗漏。

```bash
npm run type-check
npm run test
npm run lint
npm run format:check
npm run check:i18n
```

## 文档

| 文档                                                      | 内容                     |
| ------------------------------------------------------- | ---------------------- |
| `README.md`                                             | 本文件——定位、快速开始、工作面总览     |
| [design.md](./docs/design-system/design.md)             | 设计系统契约：token、组件轴、状态与主题 |
| [product-terminology.md](./docs/product-terminology.md) | 可见措辞与后端标识的对应关系         |
| [model-capabilities.md](./docs/model-capabilities.md)   | 模型能力声明与推理强度解析          |
| [backend/README.md](./backend/README.md)                | Agent Brain 启动方式与环境变量  |
| [server/README\_CN.md](./server/README_CN.md)           | 本地服务、数据库与部署            |
| [AGENTS.md](./AGENTS.md)                                | 仓库协作约定（UI、术语、校验）       |
| [NOTICE](./NOTICE)                                      | 上游版权与二次开发声明            |


## 数据与隐私

本地闭环模式下，账号、模型配置、工具配置与聊天历史保存在本机数据库，不会上传到 LunaeAI 云端——除非你主动接入外部服务（云端模型提供商、远程 MCP 等）。服务端细节见 [server/README\_CN.md](./server/README_CN.md)。



## 许可证

LunaeAI 采用 [Apache License 2.0](./LICENSE)。上游 Eigent 的版权与署名予以保留，二次开发新增与修改部分的声明见 [NOTICE](./NOTICE)。项目基于 [CAMEL-AI](https://www.camel-ai.org/) 与 Eigent 开源生态构建。

**技术栈**：TypeScript · Python · React · Electron · FastAPI · CAMEL-AI · PostgreSQL

---

> 把工作台造好，剩下的交给模型。
>
> 命令行是起点，工作台是归宿。
