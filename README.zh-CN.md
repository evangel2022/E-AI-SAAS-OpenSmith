# OpenSmith

**观测 · 追踪 · 分析 · 反馈 · 治理**  
**Observe · Trace · Analyze · Feedback · Govern**

**看清 Agent 做了什么，理解每一步为何发生。**

[English](README.md) | 简体中文

`v0.1.1 · 加固版候选发布（Hardened Release Candidate）` · `自托管` · `Apache-2.0`

**作者：** Lei Meng · **联系：** [evangel2022@163.com](mailto:evangel2022@163.com)

![OpenSmith — 面向 LLM 与 Agent 运行的自托管可观测性平台](docs/assets/readme/hero.svg)

> **发布状态 — v0.1.1 加固版候选发布。** OpenSmith v0.1.1 面向**受控试点与私有评估**，**不是**公网生产环境的 GO 结论：真实公网 HTTPS、独立第三方渗透测试、远程 CI 执行、镜像仓库/透明度日志签名、法律与商标审查、外部 KMS/真实异地容灾、生产拓扑与长时压测等外部门槛仍未关闭。在超出试点范围部署前，请先阅读[状态、限制与路线图](#状态限制与路线图)。

**快速跳转：** [为什么选择 OpenSmith](#为什么选择-opensmith) · [v0.1.1 提供什么](#v011-提供什么) · [截图展示](#截图展示) · [工作原理](#工作原理) · [架构与部署](#架构与部署) · [快速开始](#快速开始) · [配置参考](#配置参考) · [运维与数据保护](#运维与数据保护) · [常见问题](#常见问题与排查) · [文档地图](#文档地图)

---

## 为什么选择 OpenSmith

Agent 的失败很少只发生在一个地方。检索器返回了错误的文档，工具超时后被悄悄吞掉，LLM 调用在后台重试，而最终答案看起来仍然合理。没有对执行过程的记录，你只能翻应用日志、靠猜。

OpenSmith 是面向 **LLM 与 Agent 运行的自托管可观测性与分析层**。它把一次 Agent 执行变成可检查的证据链——包含嵌套 Run 的 Trace、输入输出、错误、事件、用量与成本、以及反馈——让你看清发生了什么、定位问题出在哪一步，并把下一版做得更好。

它刻意**不是** Agent 框架、模型网关、Prompt IDE 或托管云服务。你保留自己的 Agent 技术栈，数据也留在自己手里。

| 真实痛点 | 具体感受 | OpenSmith 提供什么 |
|---|---|---|
| **Agent 执行过程是黑盒** | 只能看到最终回答，看不到中间步骤、工具输出和上下文。 | 完整的 **Trace → Run** 树，包含输入、输出、错误、事件、metadata、tags、模型/提供商、Token 用量与估算成本。 |
| **多步调用链难以调试** | 嵌套工具或 LLM 调用的失败埋在日志里，父子调用的时序和先后关系不清楚。 | 父子关联、自动耗时与异常捕获、Run 树检查器，以及按 Run 查看 `agent`、`llm`、`tool`、`retriever` 等嵌套步骤。 |
| **有运行数据，没有分析证据** | 无法稳定回答“哪里在失败？有多慢？成本多少？”。 | 基于真实数据库行计算的 Dashboard：Trace/Run 数量、成功率与错误率、P50/P95 延迟、延迟直方图、Token 趋势、模型与 Run 类型分布、成本估算和最近 Run。 |
| **框架接入方式各不相同** | 埋点被绑死在某个框架或某家厂商 SDK 上。 | 框架无关的 **Python 与 TypeScript SDK**（同一套线协议），以及面向既有 OpenTelemetry 埋点的 **OTLP/HTTP Trace 接入**。 |
| **质量改进需要反馈闭环** | 人工评审和程序化评分散落在表格、聊天记录或无处可寻。 | Run 级**反馈**——点赞/点踩、数值评分、评论、自定义 key——来自人工或代码，直接显示在 Run 旁边。 |
| **治理缺少可见性** | 说不清谁能看什么、改了什么、数据保留多久、怎么导出。 | 组织角色与项目隔离、项目级哈希存储的 API Key、脱敏与载荷限制、共享限流、最小审计日志、按项目保留策略、NDJSON 导出、数据删除，以及加密备份/恢复。 |

### 五个动词，一个闭环

| 动词 | v0.1.1 中的实际含义 |
|---|---|
| **观测（Observe）** | 用 Python 或 TypeScript SDK 为任意 Agent 埋点，或通过 OTLP/HTTP 发送已有 OpenTelemetry Trace。记录耗时、载荷、事件、异常、模型/提供商、Token 与成本估算。 |
| **追踪（Trace）** | 一等公民的 **Trace → Run** 模型：一个 Trace 组织一棵 Run 树，一个 **Thread** 将一次会话或工作流中的多个 Trace 串起来。子节点先于父节点到达、延迟事件等情况可收敛；被处理的工具失败可以出现在仍然成功的父 Run 内。 |
| **分析（Analyze）** | Dashboard 聚合值来自真实数据行；无数据时显示 `—`/null，绝不编造。可按 `24h`、`7d`、`30d`、`all` 或自定义时间范围查看延迟、可靠性、Token 用量、模型/Run 类型构成与参考成本。 |
| **反馈（Feedback）** | 给任意 Run 附加点赞/点踩、评分、评论和自定义 key；可从控制台、SDK 或 API 提交。提供幂等键时写入幂等，并显示在 Trace Detail 与 Thread Detail。 |
| **治理（Govern）** | **可见性与护栏，而非自动策略：** 角色、项目隔离、Key 生命周期、脱敏、限额、审计事件、保留、导出/删除与加密备份。OpenSmith **不会**自动执行策略、自动修复故障或替你做决策，也**不是**合规认证。 |

---

## v0.1.1 提供什么

### 观测与追踪

- **Python SDK**（`opensmith-sdk`，导入名 `opensmith`）：上下文管理的嵌套 Run、通过 contextvars 自动关联父节点、耗时、异常捕获、事件、metadata、tags、Token 用量、模型/提供商、反馈、有界异步批量、重试、幂等 flush 与 shutdown。要求 Python 3.10+。
- **TypeScript SDK**（`opensmith-sdk`）：同一套线协议与追踪模型，面向 Node.js 18+；零运行时依赖，产出 ESM + CJS + 类型声明，支持同步/异步回调。
- **OTLP/HTTP Trace 接入**：支持 protobuf 与 JSON；Span 映射为 Run，并保留 OTLP 的 trace/span ID 与属性。仅接受 **Trace**；不支持 gRPC、OTLP metrics 与 OTLP logs。
- **八种 Run 类型**：`llm`、`tool`、`agent`、`chain`、`retriever`、`embedding`、`reranker`、`custom`；生命周期状态包括 `pending`、`running`，以及终态 `succeeded`、`failed`、`cancelled`、`interrupted`。
- **可靠的采集链路**：API 在同一个 PostgreSQL 事务中完成校验、脱敏并写入持久化任务，然后返回 `202`。独立 Worker 负责落库 Run、Trace、Thread 与反馈；至少一次投递配合幂等效果、有界重试、死信、租约恢复、批量部分成功与乱序容忍。
- **Threads**：共享同一 `thread_id` 的 Trace 按时间排列成一条会话/工作流时间线，汇总 Run、用量、成本与反馈。
- **Projects**：项目级数据、Key 与保留策略；控制台和 Dashboard 通过项目选择器确定作用域。

### 分析

- **Dashboard**：Trace 与 Run 数量、成功率/错误率（分子为 succeeded 或 failed，分母为全部终态 Run；cancelled/interrupted 属于终态但不计为失败）、平均及 P50/P95 延迟、累计延迟直方图、Token 总量与构成、模型与 Run 类型分布、参考成本估算、最近 Run。
- **成本是估算，不是账单。** 它基于上报的用量与内置参考价格表计算：`REFERENCE_ESTIMATE` 是参考估算；`UNPRICED` 显示为未定价，绝不计作 `$0`；本地 Ollama 运行标记为 `LOCAL_INFERENCE`，不计入云成本合计。所有成本数字只适合工程决策参考，不等于供应商发票。
- **诚实的数据语义**：没有终态 Run 时，比率和延迟保持为空而不是伪造；API 同时暴露 `data_quality` 与计算口径。

### 反馈

- Run 级的**点赞/点踩、数值评分、评论与自定义 key**。
- 来源包括 `user`、`human` 与 `programmatic`；通过 API Key 写入时服务端强制为 `programmatic`。
- 可从 Web 控制台、两个 SDK 与 API 提交；带幂等键时写入幂等，并显示在 Trace Detail、Thread Detail 与读 API 中。

### 治理 — 可见性、访问控制与运维控制

| 能力模块 | v0.1.1 的实际实现 |
|---|---|
| **角色与隔离** | 组织角色 `owner`、`admin`、`member`；`member` 可读取项目数据并导出，`owner`/`admin` 管理项目、Key、组织设置与破坏性操作；数据按组织与项目隔离。 |
| **API Key** | 项目级 `osm_live_...` Key，作用域为 `ingest`；创建时完整显示一次；静态存储为哈希；之后仅显示前缀与末四位；支持轮换与撤销。Key 用于采集/OTLP/反馈，不能用于 Web 管理。 |
| **脱敏与限额** | 内置敏感 key / PII 字段脱敏，可用 `OPENSMITH_REDACT_KEYS` 追加；超长字符串截断并留下可见标记；对单 Run、批量、OTLP、反馈与 nginx 请求体设上限。 |
| **共享限流** | 基于 PostgreSQL 的固定窗口限流，API 重启后仍生效：登录失败（默认每 300 秒每客户端 IP + 邮箱 10 次）、采集（每 Key 6000 次/分）、OTLP（每 Key 1200 次/分）、反馈（600 次/分）、查询（每用户 1200 次/分）、导出（每用户 60 次/分）；返回 `429`、`Retry-After` 与 `X-RateLimit-*`。 |
| **审计日志** | 面向认证、管理与破坏性操作的最小化只追加 `audit_events`；`owner`/`admin` 可通过 `GET /api/v1/organizations/{org_id}/audit-events` 分页/筛选查询。v0.1.1 **没有**审计控制台页面。 |
| **保留、导出与删除** | 按项目设置 `retention_days`（1–3650，留空则长期保留），由 Worker 维护；流式 NDJSON 导出；需输入确认的项目数据删除。保留策略是尽力而为的维护，不是安全擦除；备份也不会被重写。 |
| **备份与恢复** | 默认加密 `.osmbackup`（AES-256-CBC + HMAC-SHA256，PBKDF2-HMAC-SHA256 600,000 次迭代），使用独立的 256 位密钥；清单包含各表行数；错误密钥或篡改文件在触碰数据库前被拒绝；恢复后校验行数与 `/ready`。 |
| **健康检查与 HTTPS 路径** | `/api/v1/health`（存活）、`/api/v1/ready`（数据库、迁移 head、Worker 心跳）、Worker 健康检查，以及 `deploy/https/` 中面向真实域名的 Caddy + 自动 ACME 生产边缘配置。本 RC **未验证真实公共 CA HTTPS**。 |

**v0.1.1 未实现：** 自动治理或自动修复、策略引擎、SSO/SCIM、MFA、细粒度 RBAC、告警、评估数据集、Prompt 管理、HA/多副本部署、ClickHouse、大体积多模态附件对象存储，以及企业合规认证。详见[状态、限制与路线图](#状态限制与路线图)。

### 本地模型与 Web 控制台

- **真实本地模型示例（Ollama）**：`examples/local_model/` 通过 OpenAI 兼容接口调用本机 Ollama——覆盖非流式与流式、多轮对话、模型提供商上报的 Token 与显式估算的 Token、超时与故障 Trace——并通过 Python SDK 上报。内置条目覆盖 `qwen2.5:7b` 与 `llama3.1:8b`；**OpenSmith 不会下载模型**，也不依赖任何云厂商。
- **Web 控制台**（React + TypeScript + Vite + Tailwind，深色优先并支持浅色主题）：登录/首次引导、**Dashboard**、**Trace Explorer**（搜索，按状态/Run 类型/模型/Thread/时间筛选，分页）、**Trace Detail**（Run 树 + Overview、Inputs、Outputs、Error、Events、Metadata、Usage、Feedback 检查器）、**Threads** 与 **Thread Detail**、**Projects**、**API Keys**、**Settings**（个人资料、密码、组织、外观、平台/OTLP 配置、数据与危险区）。

---

## 截图展示

以下均为运行在加固版本上的 v0.1.1 Web 控制台真实截图，使用**合成的 DEMO 数据**通过真实采集 API 写入。项目名、用户、Run 名称、模型标签、Token 数、成本与反馈均为演示夹具——不包含客户数据、真实 API Key 或个人数据。截图仅用于展示，不构成性能基准。

![Dashboard — Trace、Run、可靠性、延迟、Token、估算成本、模型分布与最近 Run](docs/assets/readme/dashboard.png)

*Dashboard — 按所选项目与时间范围计算的真实聚合。指标来自已存储的数据行；未定价 Run 不计入成本，并明确计数。*

| Trace Explorer — 搜索、筛选与分页 | Trace Detail — Run 树与检查器 |
|---|---|
| ![使用合成 DEMO 数据的 Trace Explorer](docs/assets/readme/trace-explorer.png) | ![使用合成 DEMO 数据的 Trace Detail](docs/assets/readme/trace-detail.png) |

| Thread Detail — 会话时间线与反馈 | API Keys — 项目级 Key、掩码显示与生命周期 |
|---|---|
| ![使用合成 DEMO 数据的 Thread Detail](docs/assets/readme/thread-detail.png) | ![使用合成 DEMO 数据的 API Keys](docs/assets/readme/api-keys.png) |

| 首次登录 | 浅色主题 |
|---|---|
| ![OpenSmith 登录界面](docs/assets/readme/login.png) | [浅色主题下的 Settings](docs/assets/readme/settings-light-theme.png) — 控制台深色优先，并支持浅色主题。 |

---

## 工作原理

![OpenSmith 工作流程图：埋点、采集入队、处理落库、探索与行动](docs/assets/readme/workflow.svg)

1. **埋点（Instrument）** — Agent 运行并通过 Python/TypeScript SDK 或 OTLP/HTTP Exporter 上报 Run 事件、Span 或反馈。
2. **采集与入队（Ingest & queue）** — FastAPI API 校验项目 Key、验证载荷、脱敏敏感字段、执行限流与大小限制，并在一个 PostgreSQL 事务中写入持久化的 `ingestion_jobs` 行与批量幂等记录，返回 `202 Accepted`。
3. **处理与落库（Process & persist）** — Worker 领取任务（`FOR UPDATE SKIP LOCKED`），写入/更新 Run 与反馈，重算 Trace 聚合与 Thread 摘要，并执行超时、保留与任务维护。`202` 表示**已持久化入队，但尚不可查询**。
4. **探索与行动（Explore & act）** — Web 控制台通过 API 读取并展示 Run 树、输入/输出、错误、事件、Token、成本估算、分析、Thread 与反馈。Agent 和控制台都不会内联写入 Run。

**为什么这样设计？** 它把“已接受”与“已落库”分开：采集保持快速且持久，Worker 或数据库的瞬时问题不会丢失已接受的工作，乱序事件可以按采集序号安全应用。可靠性语义是至少一次投递 + 幂等效果；重复的 `batch_id`/事件 ID 在配置的回放窗口（默认 24 小时）内去重。重试次数有上限，耗尽后进入死信并按策略清理。这套机制不需要 Redis、Kafka 或独立分析存储。

---

## 架构与部署

![OpenSmith 部署架构：web、api、worker 与 PostgreSQL 位于同一台 Docker Compose 主机](docs/assets/readme/architecture.svg)

一台主机、一套 Docker Compose 栈：nginx/React **web** 层、FastAPI **api**、独立 **worker** 与 **PostgreSQL 16**。PostgreSQL 是唯一的有状态服务，同时承载持久化采集队列与可观测性数据。默认端口为 `8080`（Web）、`8000`（API，仅回环）与 `5432`（PostgreSQL，仅回环）；本次审计使用的验证 `.env` 将其覆盖为 `18080`、`18000` 与 `55433`。

| 服务 | 镜像（本地构建；未发布到任何仓库） | 职责 | 主机绑定（默认） | 健康检查 |
|---|---|---|---|---|
| `web` | `opensmith-web:0.1.1-public`，由 `frontend/` 构建 | nginx 提供 SPA，将 `/api/` 反向代理到 `api:8000`，添加安全响应头，请求体上限 5 MiB | `${OPENSMITH_WEB_BIND:-0.0.0.0}:${OPENSMITH_WEB_PORT:-8080}` → `:80` | 容器内 `/` 与 `/healthz` |
| `api` | `opensmith-api:0.1.1-public`，由 `backend/` 构建（经 `deploy/api-flat/` 扁平化） | FastAPI：认证/CSRF、项目/Key、采集、读 API、分析、导出/删除、OTLP/HTTP；启动时执行迁移 | `127.0.0.1:${OPENSMITH_API_PORT:-8000}` → `:8000` | `GET /api/v1/health` |
| `worker` | 与 `api` 同镜像；入口 `python -m app.worker` | 持久队列消费者：落库 Run/Trace/Thread/反馈，重算聚合，处理超时、保留与心跳 | 无 | `python -m app.worker --check` |
| `postgres` | `opensmith-postgres:0.1.1-public`，由 `deploy/postgres/` 构建（PostgreSQL 16） | 记录系统 + 持久队列；卷 `opensmith_pgdata` | `127.0.0.1:${OPENSMITH_POSTGRES_PORT:-5432}` → `:5432` | `pg_isready` |

**启动顺序：** `postgres` 健康 → `api` 启动并应用 Alembic 迁移 → `api` 健康 → `worker` 与 `web` 启动。API 容器在提供服务前迁移到 `head`；Worker 与 Web 等待 API 健康。v0.1.1 的迁移 head 为 `0002_security_hardening`（承接 `0001_initial`）。全新安装与原地 `0001 → 0002` 升级均已有后端测试覆盖。不要在未迁移的数据库上手动启动 Worker。

**部署边界。** 每台主机一套栈。Compose 固定了项目/卷/网络名称；同机第二套栈可能发生名称、端口冲突，甚至挂载到同一个数据卷。若要做一次性测试或恢复演练，请使用独立主机/虚拟机，或显式覆盖 `COMPOSE_PROJECT_NAME`、`OPENSMITH_PG_VOLUME`、`OPENSMITH_NETWORK` 与三个端口（见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)）。v0.1.1 不提供 Helm Chart、多主机部署、托管 PostgreSQL 或多 API/Worker 副本。

**加固镜像。** 三个 `*-public` 镜像在本地基于固定 digest 的基础镜像、离线 APK 补丁与锁定依赖构建；其摘要记录在镜像锁文件中，并绑定到发布验证包。它们**没有**推送到 Docker Hub、GHCR 或任何仓库。预构建镜像 tar 包是单独的发布资产，不在 Git 中。`docker compose up -d --build` 是可复现的源码路径；构建需要网络拉取基础镜像与依赖，运行中的栈不需要外网。

**迁移与运维：** `docker compose exec api alembic current|heads|history --verbose`；升级时 API 启动会自动迁移；受支持的“回滚”是用上一版本代码恢复升级前备份，而不是依赖 `alembic downgrade`。完整运维手册见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)。

---

## 快速开始

使用 `.env.example` 默认值的新安装，Web 地址为 **<http://localhost:8080>**（API：`http://127.0.0.1:8000/api/v1`；PostgreSQL：`127.0.0.1:5432`）。若你的 `.env` 使用其他端口——本次审计的验证栈使用 **18080 / 18000 / 55433**——请将下文中的地址替换为你的 `OPENSMITH_WEB_PORT`。

### 环境要求

| 要求 | 说明 |
|---|---|
| **Docker Desktop / Docker Engine + Compose v2** | 用 `docker compose version` 验证；不支持 Compose v1（`docker-compose`）。 |
| **操作系统** | 已验证路径为 **Windows 11 + WSL2** 与 **Linux/WSL（Ubuntu 20.04）**。**macOS 未验证**；其他操作系统/架构未验证。镜像按 `linux/amd64` 构建。 |
| **PowerShell 7+** | `scripts/quickstart.ps1`、`backup.ps1`、`restore.ps1` 需要 `pwsh`；Windows PowerShell 5.1 不足。PowerShell 备份加密辅助脚本还需要 Node.js。 |
| **bash + OpenSSL 或 Python 3** | 用于 Linux/WSL 下的 `scripts/quickstart.sh`、`backup.sh`、`restore.sh`。 |
| **主机端口** | 默认需空闲 `8080`、`8000`（回环）、`5432`（回环），或在 `.env` 中修改。 |
| **现代浏览器** | 用于 Web 控制台。 |
| **资源建议** | v0.1.1 **不提供经认证的最低配置或容量承诺**。请按自己的采集量与保留周期规划单机资源，并关注 PostgreSQL 大小/WAL、连接数、Worker 队列深度、主机磁盘以及备份/导出存储。不提供 HA 或 7×24 SLA；请先在试点中按真实负载测量。 |
| **仅开发需要** | Python 3.11+（后端一致性推荐 3.12）、前端 Node.js 22+、TypeScript SDK Node.js 18+。 |

### 1. 克隆并配置

```bash
git clone https://github.com/evangel2022/E-AI-SAAS-OpenSmith.git
cd E-AI-SAAS-OpenSmith
```

最省事的方式是快速启动脚本——**仅当 `.env` 不存在时**它才会从 `.env.example` 创建 `.env`，并生成随机 64 位十六进制 `OPENSMITH_SECRET_KEY` 与 48 位十六进制 `POSTGRES_PASSWORD`；已有 `.env` 会原样保留。

```powershell
# Windows 11 — PowerShell 7+
./scripts/quickstart.ps1
```

```bash
# Linux / WSL
bash scripts/quickstart.sh
```

想手动控制？把 `.env.example` 复制为 `.env`，将两个必填密钥替换为本地生成的随机值；绝不要提交 `.env`：

```bash
cp .env.example .env
# 在 .env 中替换：
#   POSTGRES_PASSWORD      URL 安全的随机值，例如  openssl rand -hex 24
#   OPENSMITH_SECRET_KEY   至少 32 个随机字符，例如  openssl rand -hex 32
#   OPENSMITH_COOKIE_SECURE=true   在 HTTPS 下提供服务时设置
docker compose up -d --build
```

Windows PowerShell 中可先 `Copy-Item .env.example .env` 再编辑同样的两个值（或直接使用会生成随机值的 `quickstart.ps1`）。`POSTGRES_PASSWORD` 必须是 URL 安全字符，因为它会被直接插入数据库 URL；初始化卷之后再改它不会改变已有密码。对已有数据卷，请保持 `.env` 中原来的密钥不变。

两个快速启动脚本都会执行 `docker compose up -d --build`，等待 `web` 与 `worker` 健康（最长 4 分钟），并打印 Web 地址。PowerShell 的 `-NoBuild` 使用已有镜像启动，`-Foreground` 前台运行。首次构建可能需要数分钟并需要网络。

### 2. 验证健康与就绪

```bash
docker compose ps
curl -sS http://localhost:8080/api/v1/health
curl -sS http://localhost:8080/api/v1/ready
docker compose exec api alembic current
```

- `docker compose ps` 应显示 `postgres`、`api`、`worker`、`web` 均为 running 且 healthy；启动探测期约需 20–40 秒。
- `/api/v1/health` 仅表示存活：API 进程可响应，返回版本与时间，不访问数据库。
- `/api/v1/ready` 检查数据库连通性、迁移 head 与 Worker 心跳。数据库或迁移检查失败时返回 `503`；仅 Worker 心跳过期/缺失时返回 **HTTP 200 + `status: "degraded"`**。刚启动的 Worker 可能短暂显示 `degraded`。Worker 状态值为 `ok`、`stale`、`unknown`。
- 迁移 head：`0002_security_hardening`。

```json
{
  "status": "ok",
  "version": "0.1.1",
  "checks": {
    "database": "ok",
    "migrations": "ok",
    "worker": {"status": "ok", "last_seen_at": "2026-12-24T14:00:55Z"}
  }
}
```

`/health` 正常时 `/ready` 仍可能 degraded 或 `503`；Docker 的 `restart: unless-stopped` 只响应容器退出，**不会**因 `unhealthy` 自动重启卡住的 Worker。请查看日志，而不要假设重启一定有效。

### 3. 初始化首位管理员

打开 **<http://localhost:8080>**（或你的 Web 端口）。当系统尚无任何用户时，控制台会把所有路由重定向到 `/bootstrap`，要求填写邮箱、显示名、密码与组织名。提交后创建：

- 首位用户，标记为**实例管理员**；
- 一个组织，该用户为 **owner**；
- 一个默认工作区。

系统**没有默认管理员账号和默认密码**。密码规则：10–200 个字符。首位用户创建后，bootstrap 返回 `409 bootstrap_completed`；v0.1.1 没有邮箱验证或自助重置密码。请妥善保存至少两组管理员凭据。更多用户由实例管理员通过 `POST /api/v1/admin/users` 创建（见 [docs/API.md](docs/API.md)）。

### 4. 创建项目与 API Key

1. 在控制台打开 **Projects**，创建一个项目（例如 `support-demo`）。采集数据必须归属某个项目。
2. 打开 **API Keys**，选择该项目，点击 **Create API key**。
3. **立即**复制完整 `osm_live_...` Key——它只显示一次；之后只显示前缀与末四位。
4. 把 Key 与 Web 地址放入采集端环境变量；绝不提交：

```powershell
$env:OPENSMITH_BASE_URL = "http://127.0.0.1:8080"   # 本次审计验证栈为 18080
$env:OPENSMITH_API_KEY  = "osm_live_your_project_key"
```

```bash
export OPENSMITH_BASE_URL=http://127.0.0.1:8080
export OPENSMITH_API_KEY=osm_live_your_project_key
```

API Key 仅限所属项目与 `ingest` 作用域：可发送 Run、OTLP Span 与反馈，但不能管理控制台。可在 **API Keys** 中轮换或撤销；轮换会立即撤销旧 Key。Key 以哈希形式存储，OpenSmith 不保留完整 Key。

### 5. 运行 Agent 工作流

**最快验证 —— 可运行的 Python 示例。** 在仓库根目录执行：

```bash
python -m pip install -e sdks/python
python examples/python/agent_demo.py
```

示例运行一个两轮客服 Agent 工作流，包含嵌套 `agent → retriever / tool / llm`、一次被处理的工具失败、模拟 Token 用量与反馈。它明确是**模拟**的：`mock-llm-v1` 模型不发起任何外部调用，模拟延迟与 Token 都在 metadata 中标注；但它仍会通过真实 HTTP 采集写入**你的** OpenSmith 实例。详见 [examples/README.md](examples/README.md)。

**接入你自己的 Agent —— 最小 Python SDK 模式：**

```python
from opensmith import OpenSmith

client = OpenSmith(
    base_url="http://127.0.0.1:8080",       # 省略时读取 OPENSMITH_BASE_URL
    api_key="osm_live_your_project_key",    # 省略时读取 OPENSMITH_API_KEY
)

with client.trace("support-turn", thread_id="thread-42") as trace:
    with trace.run(
        "support-agent",
        run_type="agent",
        inputs={"question": "我的订单 A-1001 到哪里了？"},
    ) as agent:
        with trace.run(
            "llm.draft_reply",
            run_type="llm",
            model="your-model",
            provider="your-provider",
        ) as llm:
            # 在这里调用你的模型，然后记录真实发生的结果。
            answer = "您的订单已发货，预计 2 个工作日内送达。"
            llm.set_outputs({"text": answer})
            llm.set_token_usage(input_tokens=120, output_tokens=48)

        agent.add_event("agent.completed", {"ok": True})
        agent.set_outputs({"answer": answer})

client.flush()                                                    # 发送待上报 Run
client.feedback(agent.id, "quality", score=1, comment="grounded and helpful")
client.shutdown()                                                 # flush、停止上报线程、关闭 HTTP
```

嵌套的 `with trace.run(...)` 会自动关联父节点；异常逃出代码块时该 Run 标记为 `failed` 并记录类型/消息/堆栈，父 Run 捕获异常后仍可成功。进程退出前必须 `flush()`/`shutdown()`。完整 API 见 [sdks/python/README.md](sdks/python/README.md)。

**TypeScript / Node.js** —— 从仓库构建 SDK（未发布到 npm），再安装示例，或通过 `file:` 依赖引用：

```powershell
cd sdks/typescript; npm ci; npm run build; cd ../..
cd examples/typescript; npm install
$env:OPENSMITH_BASE_URL = "http://127.0.0.1:8080"
$env:OPENSMITH_API_KEY  = "osm_live_your_project_key"
npm run demo
```

```ts
import { OpenSmith } from "opensmith-sdk";

const client = new OpenSmith({
  baseUrl: "http://127.0.0.1:8080",
  apiKey: "osm_live_your_project_key",
});

let rootRunId: string | undefined;
await client.trace({ name: "support-turn", threadId: "thread-42" }, async (trace) => {
  await trace.run({ name: "support-agent", runType: "agent", inputs: { question: "Where is my order?" } }, async (agent) => {
    rootRunId = agent.id;
    await trace.run({ name: "llm.draft_reply", runType: "llm", model: "your-model", provider: "your-provider" }, async (llm) => {
      llm.setOutputs({ text: "Your order has shipped." });
      llm.setTokenUsage({ inputTokens: 120, outputTokens: 48 });
    });
    agent.setOutputs({ answer: "Your order has shipped." });
  });
});

await client.feedback(rootRunId!, { key: "quality", score: 1, comment: "grounded and helpful" });
await client.shutdown();
```

完整 API 见 [sdks/typescript/README.md](sdks/typescript/README.md)。v0.1.1 中两个 SDK **未发布到 PyPI/npm**，请从仓库或本地构建安装。请使用分发名 `opensmith-sdk`——不要安装无关的裸 `opensmith` 包。

**已有 OpenTelemetry 埋点 —— OTLP/HTTP：**

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT="http://localhost:8080/api/v1/otlp"
export OTEL_EXPORTER_OTLP_PROTOCOL="http/protobuf"
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer osm_live_your_project_key"
```

Exporter 会自动追加 `/v1/traces`，因此 OpenSmith 收到的是 `POST /api/v1/otlp/v1/traces`。请发往 **Web 源站**，不要直接发 API 端口。支持 OTLP/HTTP 的 protobuf 与 JSON Trace；不支持 gRPC、metrics 与 logs。每个 Span 映射为一个 Run，并保留 OTLP 的 trace/span 标识、属性与资源元数据。详见 [docs/API.md](docs/API.md) §7。

**真实本地推理 —— Ollama 示例：** 当 Ollama 已在 `127.0.0.1:11434` 运行且已存在 `qwen2.5:7b` / `llama3.1:8b` 时，`examples/local_model/` 会通过 Python SDK 执行真实的非流式、流式与多轮调用及故障 Trace，并校验读 API 与 Dashboard。OpenSmith 不会下载模型。完整前提与诚实性说明见 [examples/local_model/README.md](examples/local_model/README.md)。

### 6. 查看 Trace

打开 **Trace Explorer**（或针对所选项目的 **Dashboard**），稍等片刻后刷新。采集是异步的：`202` 仅表示任务已持久化入队，Worker 随后落库。如果数据没有出现：

- 确认 API Key 属于控制台中当前选择的项目；
- 检查 `/ready` 与 `docker compose logs --tail=100 worker api`；
- 放宽 Dashboard 时间范围——默认 **24h**，筛选基于 UTC `start_time`，界面显示本地时间；
- 等待 Worker 心跳变为 `ok`。

---

## 配置参考

`.env` 由 Docker Compose 读取，且被 Git 忽略。请从 `.env.example` 复制、替换占位符，绝不要提交真实密钥。下表为 `.env.example` / Compose 的默认值；包含后端专用与工具变量的完整注释清单见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)。

| 变量 | 默认值 | 用途 / 安全说明 |
|---|---|---|
| `COMPOSE_PROJECT_NAME` | `opensmith` | Compose 项目名。 |
| `OPENSMITH_WEB_BIND` | `0.0.0.0` | Web 主机绑定。放在本地 TLS 代理之后或加防火墙时设为 `127.0.0.1`。 |
| `OPENSMITH_WEB_PORT` | `8080` | 对外 Web 源站（SPA + `/api` + OTLP 代理）。审计 `.env` 使用 `18080`。 |
| `OPENSMITH_API_PORT` | `8000` | 仅回环的直连 API 端口；SDK/OTLP 通常应使用 Web 源站。 |
| `OPENSMITH_POSTGRES_PORT` | `5432` | 仅回环的 PostgreSQL 端口，供运维工具使用。审计 `.env` 使用 `55433`。 |
| `POSTGRES_USER` / `POSTGRES_DB` | `opensmith` / `opensmith` | 数据库角色与库名。 |
| `POSTGRES_PASSWORD` | **必填** | URL 安全随机值（如 48 位十六进制）。仅在数据卷首次初始化时生效。 |
| `OPENSMITH_SECRET_KEY` | **必填** | 至少 32 个随机字符；用于签名会话令牌。修改会使现有会话失效。请在仓库外保留副本。 |
| `OPENSMITH_ENV` | `production` | 运行环境标签；production 会拒绝内置开发密钥。 |
| `OPENSMITH_COOKIE_SECURE` | `false` | 浏览器经 HTTPS 访问时设为 `true`；在纯 HTTP 下设 `true` 会导致登录无法保持。 |
| `OPENSMITH_TRUST_PROXY_HEADERS` | `true` | 信任 `X-Real-IP`/首个 `X-Forwarded-For`，用于登录限流与审计 IP。自带 nginx 会覆盖这些头，因此默认安全；若 API 可绕过净化代理直连，请设为 `false`。 |
| `OPENSMITH_MAX_PAYLOAD_BYTES` | `262144` | 单 Run 脱敏载荷上限（256 KiB）；超限事件以 `payload_too_large` 或 OTLP partial success 拒绝。 |
| `OPENSMITH_MAX_BATCH_BYTES` / `OPENSMITH_MAX_BATCH_EVENTS` | `1048576` / `500` | 批量请求体与事件数上限。 |
| `OPENSMITH_OTLP_MAX_BODY_BYTES` | `4194304` | OTLP 请求体上限（4 MiB）。 |
| `OPENSMITH_JOB_MAX_ATTEMPTS` | `8` | 可重试采集失败进入死信前的最大尝试次数。 |
| `OPENSMITH_RUN_TIMEOUT_SECONDS` | `86400` | 超过 24 小时仍未进入终态的 Run 会被标记为 `interrupted`（`run_timeout`）。 |
| `OPENSMITH_RETENTION_SCAN_SECONDS` | `300` | Worker 维护周期。 |
| `OPENSMITH_JOB_RETENTION_HOURS` | `24` | 清理成功任务与批量回放记录；也是默认回放去重窗口。 |
| `OPENSMITH_RATE_LIMIT_INGEST_PER_MINUTE` / `_OTLP_` / `_FEEDBACK_` | `6000` / `1200` / `600` | 按 Key/身份的共享固定窗口限流。 |
| `OPENSMITH_RATE_LIMIT_QUERY_PER_MINUTE` / `_EXPORT_` | `1200` / `60` | 按 Web 用户的查询与导出限流。 |
| `OPENSMITH_REDACT_KEYS` | 空 | 在内置列表之外额外脱敏的逗号分隔敏感 key 名。 |
| `OPENSMITH_PRICES_PATH` | 空 | 可选的自定义参考价格表；必须同时挂载到 **api 与 worker**，配置错误可能导致成本任务进入死信。留空使用内置价格表。 |

**不能通过 `.env` 调整的固定限制：** nginx 请求体 **5 MiB**、单 Run 创建/修改 **512 KiB**、反馈 **64 KiB**。登录限流默认为每个客户端 IP + 规范化邮箱 **300 秒 10 次失败**。`OPENSMITH_LOGIN_MAX_ATTEMPTS` 等部分后端变量仅在直接运行后端或使用 Compose override 时生效，不会由出厂 `x-backend-env` 传入；详见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §3.5。

**安全提示：** 数据库密码务必使用 URL 安全字符；不要把 `OPENSMITH_API_PORT` 或 `OPENSMITH_POSTGRES_PORT` 暴露到公网；HTTPS 下保持 `OPENSMITH_COOKIE_SECURE=true` 并置于可信边缘之后；`.env`、备份密钥和 `.osmbackup` 文件不得进入 Git；不要把 `docker compose config` 输出（会渲染密钥）粘贴到 issue。任何非本地部署前，请先阅读 [SECURITY.md](SECURITY.md) 与 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §12–§13；受支持的生产 TLS 路径是 [deploy/https/README.md](deploy/https/README.md)，本版本**未针对真实公网 CA/域名验证**。

---

## 运维与数据保护

### 日志、停止与重启

```bash
docker compose logs -f api worker web postgres
docker compose logs --tail=200 api worker
docker compose ps
docker compose restart worker
docker compose down                         # 停止；保留 opensmith_pgdata 与全部数据
```

> **绝不要对你在意的实例执行 `docker compose down -v`。** 它会移除 `opensmith_pgdata` 卷并**清空整个数据库**——用户、项目、Key、Trace、反馈与审计行都会丢失。`docker volume rm opensmith_pgdata` 以及 Docker Desktop 的卷清理/重置同理。请先备份，并在一次性栈上演练恢复。Compose 未配置 Docker 日志轮转；长期运行请配置 `json-file` 上限或外部日志驱动，并把备份/导出放在 Docker 虚拟机磁盘之外。

停止、重建镜像或卸载都不会自动删除数据；导出/删除与保留策略都是显式操作。

### 备份与恢复（默认加密）

v0.1.1 备份是 **AES-256-CBC + HMAC-SHA256** 信封（PBKDF2-HMAC-SHA256，600,000 次迭代），内含 JSON 清单：应用版本、Alembic revision、各表行数与 dump SHA-256。**密钥与备份分离**；密钥丢失将无法恢复加密备份。请为密钥选择**仓库外**的显式受保护路径（如下例）；不要把密钥与备份放在一起，也不要提交到 Git。

```powershell
# Windows — PowerShell 7+；加密辅助脚本需要 Node.js
./scripts/generate-backup-key.ps1 -OutFile "$env:USERPROFILE\opensmith-secrets\backup-key"   # 仅生成一次；在密码管理器中另存副本
./scripts/backup.ps1 -KeyFile "$env:USERPROFILE\opensmith-secrets\backup-key"                 # -> backups/opensmith-<UTC>.osmbackup
./scripts/restore.ps1 -File .\backups\opensmith-<UTC>.osmbackup -KeyFile "$env:USERPROFILE\opensmith-secrets\backup-key"
```

```bash
# Linux / WSL — bash + OpenSSL + Python 3
./scripts/generate-backup-key.sh --out "$HOME/.opensmith-backup-keys/backup-key"
./scripts/backup.sh --key-file "$HOME/.opensmith-backup-keys/backup-key"
./scripts/restore.sh ./backups/opensmith-<UTC>.osmbackup --key-file "$HOME/.opensmith-backup-keys/backup-key"
```

- `backup.*` 对运行中的 `postgres` 服务执行 `pg_dump -Fc`；API 与 Worker 可继续运行，快照保持一致。默认输出 `backups/opensmith-<UTC>.osmbackup`；可传入输出目录，将副本写到主机之外。`-Plaintext`/`--plaintext` 仅用于本地兼容并会醒目告警。
- `restore.*` 是**破坏性操作，会替换全部数据库数据**。它会在停止 `api`/`worker` **之前**验证文件与密钥；错误密钥、篡改或截断文件会 fail closed。脚本要求输入 `RESTORE`（`-Force`/`--force` 可跳过），停止 API/Worker，执行 `pg_restore --clean --if-exists --no-owner --single-transaction`，重启并等待 `/ready`，再对照清单校验恢复后的行数。受支持的是同版本恢复；恢复 v0.1.0 明文备份不会保留 v0.1.1 的审计与限流行。恢复不是选择性合并。请先在一次性栈上测试。
- 备份包含整个数据库：用户邮箱、密码哈希、API Key 哈希、Trace 载荷与审计行；请视为高敏感数据。备份不包含 `.env`、`OPENSMITH_SECRET_KEY` 或备份密钥。删除数据或保留策略清理后，旧备份不会被重写。
- `generate-backup-key.*` 会拒绝写入 `backups/`、内部保留目录、`.git/` 或任何未被忽略的工作树路径。默认路径是 Git 忽略的临时路径；正式密钥请显式使用仓库外的受保护路径，并单独保管密钥。

完整流程、丢失数据卷后的恢复与一次性栈演练见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §8。公开签名验证包同时记录了配套通知包的目录树哈希，见[发布验证与签名](#发布验证与签名)。

### 导出、删除与保留

- **导出：** **Settings → Data & danger zone** → 将项目数据导出为流式 NDJSON（`GET /api/v1/projects/{project_id}/export`）。包含 trace/run 记录、反馈与导出元数据；**不包含** API Key 哈希或会话令牌。导出限流：每用户 60 次/分。
- **删除：** **Settings → Data & danger zone** → 永久删除项目数据，需要输入确认。API 会取消该项目的排队采集任务，删除 Trace/Run/反馈并返回数量。删除不会重写已有备份；已在途或延迟的 Worker 任务可能需要在队列排空后再删除一次。
- **保留：** 在 **Projects** 或通过 `PATCH /api/v1/projects/{id}` 设置 `retention_days` = `1..3650`，或 `null`（默认长期保留）。Worker 在启动时及每 `OPENSMITH_RETENTION_SCAN_SECONDS`（默认 300 秒）执行维护。保留期按 Trace 的 `start_time` 计算，因此长时运行的 Trace 可能比预期更早过期；删除最多延迟一个扫描周期；保留策略不会取消排队任务；被删除的行可能仍留在 PostgreSQL 页面/WAL、备份与 Docker 磁盘中。它是**尽力而为的维护，不是合规级擦除或法律保留**。

### 更新与回滚

1. **先备份**（加密），把 `.osmbackup` 与 `.env` 复制到主机之外，并单独保存备份密钥。记录当前源码版本、`docker compose ps` 与 `alembic current`。
2. 阅读 [CHANGELOG.md](CHANGELOG.md)；更新源码；对照 `.env.example` 检查 `.env` 新增变量。
3. 执行 `docker compose up -d --build`；API 启动时自动应用待执行迁移。
4. 验证 `/ready`、日志、登录、Dashboard、写入一条测试 Trace，并再备份一次。
5. 如果迁移或健康检查失败，不要反复重启半迁移的数据库：保存日志，用上一版本代码恢复升级前备份，并启动上一版本。`alembic downgrade` 不是通用回滚方案，也不在本手册的演练范围内。PostgreSQL 大版本升级不自动化。

---

## 开发与测试

贡献流程与约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。以下命令是仓库文档中的检查方式；本次 README 审计**没有**修改应用/运行时/依赖代码，也没有在本轮重跑完整测试套件。下表中的结果是**加固版最终 `*-public` 镜像的发布验证测试证据**——不是认证、保证，也不是第三方安全评估。

```bash
# 后端 — 使用真实 PostgreSQL 16 的专用测试库。
# 测试套件会 drop/recreate 该库的 public schema：绝不要指向真实数据！
docker run --rm -d --name opensmith-test-pg \
  -e POSTGRES_USER=opensmith -e POSTGRES_PASSWORD=opensmith_test_password \
  -e POSTGRES_DB=opensmith_test -p 127.0.0.1:55432:5432 postgres:16-alpine
cd backend && python -m venv .venv
# Windows: .venv\Scripts\activate    POSIX: source .venv/bin/activate
pip install -r requirements-dev.txt
# Windows PowerShell: $env:TEST_DATABASE_URL = "postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test"
export TEST_DATABASE_URL=postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test
pytest

# 前端
cd frontend && npm ci
npm run dev            # 默认将 /api 代理到 http://127.0.0.1:8000；其他 API 端口请设 VITE_API_PROXY_TARGET
npm run typecheck && npm run test:run && npm run build

# SDK
cd sdks/python && pip install -e ".[dev]" && pytest
cd ../typescript && npm ci && npm run build && npm test
```

| 证据领域 | v0.1.1 加固镜像的记录结果 | 范围 / 注意事项 |
|---|---|---|
| 后端 | **241 通过** | 针对真实 PostgreSQL 16 测试库的 pytest；约 477 秒。 |
| 前端 | typecheck 0 错误；**81/81** Vitest；构建通过 | 组件/逻辑测试；真实浏览器验收另计。 |
| Python SDK | **97 通过**，1 跳过 | 本地 mock/HTTP 测试；不是云厂商测试。 |
| TypeScript SDK | **91 通过**；typecheck + build | 本地 mock HTTP 服务。 |
| OTLP 实测 | **8/8** | 真实 OTLP/HTTP Exporter 路径。 |
| 本地模型 | **727/727 项检查** | 真实调用 Ollama `qwen2.5:7b` 与 `llama3.1:8b`；不代表云厂商计费/稳定性。 |
| Chromium 浏览器验收 | 最终镜像 **9/9** | 合成 DEMO 数据。完整 Chromium/Firefox/WebKit 矩阵在较早 RC 上执行，未在最终加固基础镜像上重跑。 |
| 内部安全回归 | 17/17；81/81（含 API 重启）；273/273 主环境 + 273/273 隔离环境 | 仅内部测试；**不是**独立渗透测试或认证。 |
| 可靠性与 DR | Worker 崩溃恢复：4,000 Runs、58.4 秒、0 死信/重复；DR **65/65** 项检查 | 单次演练；在一次 39 行合成数据演练中测得 RPO 3.51 秒 / RTO 37.78 秒——仅为观测值，不是 SLA 承诺。 |
| 本地 HTTPS | 51/51 校验器 + 44/44 runner | Caddy 内部 CA、回环地址；**不是**公网 CA/域名验证。 |
| 签名 / SBOM | 35/35 校验；20/20 负向测试；10/10 SBOM 有效 | 离线本地密钥分离签名；无仓库附着签名、Rekor、OIDC 或 SLSA。 |
| 镜像漏洞扫描 | API **0C/0H**；Web **0C/0H** + 1 Medium（`zlib`）；PostgreSQL **0C/0H**；API/PostgreSQL 各 1 Unknown（`krb5`） | Trivy 0.77.0，DB `2026-12-24T07:22:07Z`。**最新漏洞库重扫仍待完成**；不能证明之后发布的 CVE 情况。 |

**不作以下声明：** 远程 GitHub Actions 已执行（工作流存在，但没有托管运行证据）、7×24 长时压测、HA/故障切换、生产吞吐目标、云厂商账单准确性，或独立安全认证。真实栈浏览器验收、备份恢复与运行时检查不在托管 CI 中运行。

---

## 常见问题与排查

| 现象 | 可能原因 | 处理方式 |
|---|---|---|
| `docker compose up` 报错 `Set POSTGRES_PASSWORD in .env` / `Set OPENSMITH_SECRET_KEY in .env` | `.env` 缺少必填变量或为空 | 将 `.env.example` 复制为 `.env`，填入随机值（或使用快速启动脚本）。真实部署不要使用占位符。 |
| `bind: address already in use`（8080 / 8000 / 5432） | 其他进程或栈占用了端口 | 找到并停止占用进程（Windows：`netstat -ano | findstr :8080`；Linux：`lsof -i :8080`），或在 `.env` 修改 `OPENSMITH_WEB_PORT` / `OPENSMITH_API_PORT` / `OPENSMITH_POSTGRES_PORT` 后执行 `docker compose up -d`。 |
| API 日志：`password authentication failed for user "opensmith"` | `.env` 中的 `POSTGRES_PASSWORD` 与已有 `opensmith_pgdata` 卷初始化时的密码不一致（例如后来改过） | 在 `.env` 恢复最初的 URL 安全密码，或在 PostgreSQL 中 `ALTER ROLE` 后同步修改 `.env`，再重启 API/Worker。重建卷能修复，但**会删除数据**——务必先备份。 |
| `/ready` 返回 503 或“database unavailable” | PostgreSQL 未健康、密码错误、URL 转义问题、磁盘/卷问题或迁移不匹配 | 执行 `docker compose ps postgres`、`docker compose logs postgres api`；用 `docker system df` 检查磁盘；确认 `POSTGRES_PASSWORD` 为 URL 安全十六进制。若迁移失败，保存日志并恢复匹配的升级前备份，不要反复重启。 |
| API 正常，但 `/ready` 显示 `degraded` / Worker stale 或 unhealthy | Worker 崩溃、仍在启动、连不上数据库；心跳超过 30 秒；迁移未应用 | `docker compose logs --tail=200 worker`；`docker compose exec worker python -m app.worker --check`；`docker compose restart worker`；确认 `alembic current` 为 `0002_security_hardening`。Docker 健康状态不会自动重启卡住的 Worker。 |
| Web 显示“Cannot reach the OpenSmith API” / nginx 502 | API 不健康/不可达、代理/上游问题或浏览器缓存 | `curl http://localhost:8080/api/v1/health`；`docker compose ps`；`docker compose logs api web`；确认 Web 端口映射。API 容器重建后 nginx 约 10 秒内会重新解析，持续失败请强刷。 |
| 登录成功但马上又回到登录页 | `OPENSMITH_COOKIE_SECURE=true` 却用纯 HTTP 访问、Cookie 被拦截或时钟偏差 | 使用 HTTPS 并保持 `true`，或本地 HTTP 测试时设为 `false`。确认浏览器允许该源站的 Cookie。 |
| Agent 采集 / OTLP 返回 `401 invalid_api_key` 或 `403` | Key 错误、已撤销/轮换、复制不完整、属于其他项目、缺少 `ingest` 作用域或端点不对 | 创建时复制完整 `osm_live_...` Key；确认项目；轮换后更新采集端环境变量。OTLP 请使用 **Web** 源站与 `/api/v1/otlp`，协议 `http/protobuf`；不支持 gRPC。Web 管理操作中 `member` 只读，API Key 不能管理控制台。 |
| `413` / `429` / `payload_too_large` / `rate_limited` | 请求超过 nginx 5 MiB、OTLP 4 MiB、批量 1 MiB、单 Run 512 KiB、反馈 64 KiB 或单 Run 256 KiB；或触发共享限流 | 减小批量/Span/载荷，或提高对应 `OPENSMITH_*` 上限（超过 5 MiB 需自定义 nginx 构建）。遇到 `429` 请遵循 `Retry-After` 并带抖动退避；调整 `OPENSMITH_RATE_LIMIT_*`。被拒绝的请求不会入队。 |
| 返回 `202` 但 UI 看不到 Trace | Worker 尚未落库、Worker 停止、项目不对，或数据不在所选时间范围 | 等待几秒后刷新；检查 `/ready` 与 Worker 日志；选择 API Key 所属项目；放宽 Dashboard 范围（默认 `24h`，筛选基于 UTC `start_time`）。队列深度排查见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §10。 |
| Dashboard 显示 `—`/null 或成本 `unpriced` | 范围内没有终态 Run；取消/中断的 Run 不计入延迟；未上报用量或模型未知 | 这是预期的数据语义，不是故障。写入带用量与终态的 Run，使用价格表内模型或自定义 `OPENSMITH_PRICES_PATH`，并查看 API 的 `data_quality`/`cost_basis`。未定价绝不计作 `$0`。 |
| 备份/恢复报密钥错误、篡改或行数不匹配 | 密钥不匹配；加密文件被修改/截断；明文备份未显式声明；schema/版本不匹配；恢复后 `/ready` 失败 | 加密恢复必须使用原始密钥；明文需显式 legacy 标志。错误密钥（exit 3）、篡改（exit 4）与拒绝（exit 2）都发生在修改数据库之前。exit 6 请检查 `/ready`、API 日志与恢复计数；在匹配版本上用新备份恢复。不要绕过清单校验。 |
| 全部登录失败 / 管理员密码丢失 | v0.1.1 没有自助或邮件重置密码 | 请保存至少两组管理员凭据。仍有权限的实例管理员可通过 `POST /api/v1/admin/users` 创建用户；否则恢复拥有访问权限时的备份。数据库级干预仅限有资质且有备份时进行。 |
| Windows 脚本报错（`Convert.ToHexString`、执行策略） | 使用了 Windows PowerShell 5.1 或执行策略限制 | 使用 PowerShell 7+（`pwsh -File ./scripts/quickstart.ps1`），或在 WSL/Git Bash 中运行 bash 脚本，或手动执行 Compose 步骤。 |
| `docker compose down` 再启动后数据消失 | 卷被移除（`down -v`、`docker volume rm`、Docker Desktop 重置），或使用了其他项目/卷 | 用 `docker volume ls` 检查 `opensmith_pgdata`；恢复最新备份。**绝不要对真实实例使用 `down -v`。** |

更详细的诊断（队列/死信 SQL、恢复演练、TLS 与代理排查）见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §15。寻求帮助时请附上 `docker compose ps`、脱敏日志、`/health` 与 `/ready`；**绝不要包含 `.env`、API Key、Cookie、密码或真实 Trace 载荷。**

---

## 状态、限制与路线图

### 当前状态

**v0.1.1 是面向受控试点/私有评估的加固版候选发布——不是公网生产 GO，也不是经过认证的产品。** 工程加固在既定范围内已基本完成并验证；外部门槛与授权事项仍未关闭。本项目不声明、也不暗示已获得独立第三方安全认证、7×24 SLA 或法律/商标审查通过。

| 未关闭门槛 | 本 RC 的状态 |
|---|---|
| 真实公网 HTTPS（域名 + CA/ACME） | **未运行 / 受阻（BLOCKED）** —— 没有可用的公网域名、DNS、入口或 ACME 账户。Caddy 自动 ACME 配置与内部 CA 端到端测试通过，但这不等于公网 CA 验证。 |
| 独立第三方渗透测试 | **未运行 / 受阻** —— 只有内部安全回归；没有供应商、合同或授权。内部结果不能替代独立测试。 |
| 远程 CI（GitHub Actions） | **未运行** —— 工作流存在并经过静态/本地验证；不声明任何托管运行证据。 |
| 仓库签名、Rekor、OIDC/Fulcio、SLSA | **未运行 / 受阻** —— 只有针对清单与镜像描述符的**离线本地密钥** cosign 分离签名。没有仓库附着签名、发布材料透明度记录、OIDC 身份或 SLSA。 |
| 法律、商标与通知合规 | **未取得** —— 仅有工程审查，不是法律批准。`OpenSmith` 存在同名冲突（见下）；通知包随附交付，未写入冻结镜像。 |
| 外部 KMS / 真实异地容灾 | **未运行** —— 已测试本地加密密钥托管与模拟异地；没有外部 KMS/HSM/Vault、真实第三方异地存储或调度器。RPO/RTO 来自单次演练，不是承诺。 |
| 生产拓扑、真实客户端 IP、CDN/WAF、长时压测 | **未运行** —— 仅单机 Docker Desktop/本地拓扑；无 HA、无生产负载/长时压测、无真实远端 IP 验证。 |
| 最新漏洞库重扫 | **待完成** —— 扫描使用当时可用的 Trivy DB（`2026-12-24T07:22:07Z`）；新库下载受网络限制。0 Critical/0 High 仅对该数据库有效。 |
| 经授权的 commit/tag/push/发布 | 本次审计未发布任何公共镜像仓库、包仓库或托管 Release。 |

### 限制与非目标

- **不是 Agent 运行时或框架。** OpenSmith 不执行 Agent、不托管模型、不管理 Prompt、不评估数据集、不执行策略；它只观测并存储你埋点上报的内容。云厂商账单准确性、供应商认证与稳定性均未验证；本地模型证据仅限 Ollama。
- **治理是可见性 + 护栏。** 没有自动治理、自动修复、策略引擎、SSO/SCIM、MFA、细粒度 RBAC、告警、法律保留或合规认证（如 SOC 2 / ISO 27001 / GDPR 认证）。审计覆盖范围很小且只有 API；`audit_events` 不是防篡改账本。
- **数据限制。** 保留策略是尽力而为且基于 `start_time`；删除与保留不会重写备份，也不保证安全擦除；不存储大体积多模态附件；无 ClickHouse 或对象存储。不支持 OTLP metrics/logs 与 gRPC。没有内置 Prometheus/Grafana 集成或 OTLP metrics 导出；请使用控制台、读 API、`/health` 与 `/ready`。
- **部署限制。** 单主机、每主机一套栈、linux/amd64；无 HA/多副本、无托管 PostgreSQL、无 Kubernetes/Helm、未验证 macOS 或其他云、无生产拓扑/长时压测。默认 Compose 无日志轮转。资源消耗随保留载荷与保留周期增长；没有容量认证。
- **浏览器 / 体验限制。** 最终镜像 Chromium 验收 9/9 通过；较早的 Firefox/WebKit 矩阵未在最终加固基础镜像上重跑。未验证 macOS Safari、Edge、移动设备与正式无障碍审计。没有邮箱验证或自助重置密码。
- **名称、品牌与许可证。** 其他公开项目也在使用 `OpenSmith`；本项目与其无关联，也未声明或取得商标权。请勿用裸 `opensmith` 包名或 `github.com/opensmith` 账号发布/安装本项目；SDK 预期分发名为 `opensmith-sdk`（导入名 `opensmith`）。未取得法律意见。工程侧的许可证/通知工作不是法律批准；配套通知与已知缺口见 [deploy/notices/README.md](deploy/notices/README.md)。

### 安全扫描残留（可用漏洞库）

使用 Trivy 0.77.0 与可用 DB `2026-12-24T07:22:07Z`：API、Web、PostgreSQL 三个镜像均为 **0 Critical / 0 High**；Web 有 **1 个 Medium**（`zlib`），API 与 PostgreSQL 各有 **1 个 Unknown**（`krb5`）。最新漏洞库重扫待完成。这些是工程扫描结果，不是安全认证。仅开发期 npm 依赖的发现不会进入运行时镜像。安全模型、漏洞上报与运维加固见 [SECURITY.md](SECURITY.md)。

### 发布验证与签名

公开验证包位于 [`release/v0.1.1/`](release/v0.1.1/README.md)：确定性发布清单、离线 cosign 分离签名（本地 ECDSA P-256 密钥，附公钥）、各镜像描述符、最终镜像与基础镜像的 CycloneDX SBOM，以及源码文件与配套通知包的目录树哈希。最终通知并入后，清单与签名可能重新签发；请始终以验证包中的实际文件为准，不要写死哈希。仅需 Python 3.10+ 与 cosign v3.1.7，即可在干净检出中验证，无需任何私钥或内部报告：

```bash
python scripts/public-release/signing/verify_public_release.py --repo-root .
```

该验证包**不是**仓库附着签名，也没有 Rekor 记录、keyless/OIDC 或 SLSA 证明；它证明的是发布密钥控制下的完整性，而不是独立构建来源。在调试工具行为期间，有两个一次性**测试密钥**的 blob 进入过公共 Rekor 日志；它们不绑定任何发布材料，发布签名本身为离线签名（0 条 tlog）。镜像 tar 包不在 Git 中；如需校验其哈希与 digest，请通过 `--tars-dir` 单独提供。配套第三方通知包位于 [deploy/notices/](deploy/notices/README.md)：**最终合并通知文档**为 [deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md)，范围、OS 包附录与已知缺口见 [deploy/notices/README.md](deploy/notices/README.md)。冻结镜像**未**重建以嵌入该通知包，镜像内的旧通知描述的是加固前镜像。部分 OS 包通知仅为元数据；不要将通知包视为法律审查通过。

### 路线图

以下为方向，不构成交付承诺；不承诺具体日期。

- **v0.1.1 — 加固版候选发布（本次发布）：** 本地 Ollama 集成、基于 PostgreSQL 的共享限流、最小审计日志、扩展脱敏、加密备份/恢复、TLS/HTTPS 自动化、Linux/WSL 与跨浏览器证据、SBOM/许可证审计以及加固后的基础镜像。
- **v0.2 — 评估工程：** 数据集/样例、评估器与实验，通过 `(project_id, run_id)` 引用 Run，并以现有反馈作为 Run 关联信号。v0.1.1 没有预建评估表。
- **v0.3 — Agent 工程与治理增强：** 与 Run 关联的 Prompt/版本管理与治理能力，建立在反馈与评估之上。v0.1.1 没有预建 Prompt 或规则表。

更长期意向（明确未交付）：SSO/SCIM 与细粒度 RBAC、MFA、告警/成本预算、HA 与托管部署、大体积多模态附件存储，以及 ClickHouse/分布式分析。

---

## 文档地图

| 文档 | 内容 |
|---|---|
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | 完整运维手册：环境要求、端口、全部环境变量、迁移、日志、加密备份/恢复、导出/删除/保留、队列/死信、升级、TLS 与排查。 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 设计目标、运行拓扑、数据模型、采集可靠性、组件边界与非目标。 |
| [docs/API.md](docs/API.md) | HTTP 契约：认证/CSRF、Run/Trace/Thread/反馈 API、采集、OTLP 映射、限额、脱敏、成本与分析语义。 |
| [sdks/python/README.md](sdks/python/README.md) · [sdks/typescript/README.md](sdks/typescript/README.md) | SDK 安装、追踪 API、反馈、批量/重试/flush、配置与测试。 |
| [examples/README.md](examples/README.md) · [examples/local_model/README.md](examples/local_model/README.md) | 模拟客服 Agent 示例与真实 Ollama 本地模型示例。 |
| [deploy/https/README.md](deploy/https/README.md) | 生产 Caddy + ACME HTTPS 边缘：overlay、预检、运维、验证及仍未关闭的事项。 |
| [deploy/notices/README.md](deploy/notices/README.md) · [deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md) | 配套第三方许可证/通知包、OS 包附录与已知缺口。 |
| [release/v0.1.1/README.md](release/v0.1.1/README.md) | 公开发布验证包：清单、签名、SBOM、哈希、信任边界与验证命令。 |
| [SECURITY.md](SECURITY.md) | 漏洞上报、安全模型、运维加固与已知限制。 |
| [CONTRIBUTING.md](CONTRIBUTING.md) · [CHANGELOG.md](CHANGELOG.md) | 贡献流程与发布历史。 |
| [LICENSE](LICENSE) | Apache License 2.0。 |

发布后欢迎提交公开 Issue 与 Pull Request；安全漏洞请按 [SECURITY.md](SECURITY.md) 私下上报，不要在公开 Issue 中包含利用细节。

---

## 作者与联系

**由 Lei Meng 设计与开发。**

问题反馈、试点使用或合作交流：**[evangel2022@163.com](mailto:evangel2022@163.com)**

安全漏洞请遵循 [SECURITY.md](SECURITY.md) 私下报告，不要把利用细节发送到公开联系邮箱。OpenSmith 是独立开源项目，与使用 OpenSmith 名称的其他项目不存在关联或背书关系。

## 许可证

OpenSmith 以 **Apache License 2.0** 授权。见 [LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。Copyright 2026 OpenSmith Contributors。

第三方依赖仍适用各自许可证；最终合并通知文档为 [deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md)，范围与已知缺口见 [deploy/notices/README.md](deploy/notices/README.md)。本次发布中的许可证与通知整理属于工程准备，**不构成法律意见或法律批准**；再分发前请阅读这两份文档。

---

[返回顶部](#opensmith) · [English](README.md) · **作者：** Lei Meng · **联系：** [evangel2022@163.com](mailto:evangel2022@163.com)
