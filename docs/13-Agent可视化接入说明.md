# 13 · Agent 调用可视化接入说明 v1.0

> 脚本：[`scripts/check_tracing.py`](../scripts/check_tracing.py) · [`scripts/export_agent_graph.py`](../scripts/export_agent_graph.py)
> 静态资源：[`api/static/mermaid.min.js`](../api/static/mermaid.min.js)
> 产出：[`var/viz/agent_arch.html`](../var/viz/agent_arch.html) · [`var/viz/agent_graph.mmd`](../var/viz/agent_graph.mmd)
> **本文只讲接入，不改任何业务代码。**（`graph/`、`services/`、`api/app.py` 一行未动）

---

## 0. 先明确一件事：你要「看什么图」

本项目是 deepagents 架构：主 Agent + 3 个只读子 Agent。但**子 Agent 不在编译期的图里**：

| 想看的东西 | 能不能画 | 靠什么 |
|---|---|---|
| 主 Agent 的 LangGraph 拓扑 | ✅ | `get_graph().draw_mermaid()`（已装 langchain_core） |
| 主 Agent → 子 Agent 的**架构关系** | ✅ | 手绘（本文的 `agent_arch.html`），因为图里没有 |
| 子 Agent 的**真实调用链**（谁调了谁、调了什么工具、耗时） | ✅ | **只能靠运行时追踪**（LangSmith / Langfuse） |

实测证据（`scripts/export_agent_graph.py` 的输出）：

```
运行图真实节点: ['model', 'tools', '_ParentNotifierMiddleware.after_agent', 'PatchToolCallsMiddleware.before_agent']
子 Agent 在图中吗: 否（符合预期）
```

原因在 `deepagents 0.7.46` 源码：`SubAgentMiddleware` 只把 `task` 暴露成一个普通 Tool，
真跑的时候才在 `_compile_spec()` 里临时 `create_sub_agent()`，跑完即丢（`middleware/subagents.py:804-835`）。
**换成 LangSmith、Langfuse、AgentPrism、Graphviz 都一样——编译器面前没有子 Agent 这个对象。**

---

## 1. 三个免费方案对比（2026-12 实测价格）

| 方案 | 免费档 | 自托管 | 子 Agent 可见 | 需要改代码 | 本项目适配度 |
|---|---|---|---|---|---|
| **LangSmith Developer** | **$0/seat/月**，5k base traces/月，1 seat | 仅 Enterprise（定制价） | ✅ `task` 下挂完整子链 | **否**（纯环境变量） | ⭐⭐⭐⭐⭐ 最省 |
| Langfuse Cloud Hobby | **免费**，50k units/月，30 天留存，2 用户 | — | ✅ 嵌套 observation | 需装 `langfuse` SDK + 1 处 config | ⭐⭐⭐ |
| Langfuse OSS | **MIT，全功能免费** | ✅ Docker Compose | ✅ | 同上 | ⭐⭐（要 Docker 全家桶） |
| LangSmith Plus | $39/seat/月，10k traces | — | ✅ | 否 | 仅当超 5k traces |

价格来源：[langchain.com/pricing](https://www.langchain.com/pricing)、[langfuse.com/pricing](https://langfuse.com/pricing)、[langfuse 自托管定价](https://langfuse.com/pricing-self-host)。

### 为什么选 LangSmith 进本项目

1. **`langsmith 0.16.9` 已经装了**——它是 `deepagents 0.7.46` 的硬依赖（`wheels/` 里有它的 wheel），不需要新增任何包；
2. **纯环境变量开关**，`create_deep_agent()` 内部自动接进 run tree，`graph/agent.py` 不动；
3. **`core/config.py` 的 `extra="ignore"`** 保证新增 `LANGSMITH_*` 键不会让 `Settings` 校验失败；
4. 免费额度（5k traces/月）对这个「一次问答 1 个 trace」的底座远超所需。

---

## 2. 接入 LangSmith（两段式开启）

### 2.1 准备（一次性）

1. 打开 <https://smith.langchain.com/> 注册（免费，无需信用卡）；
2. 进 Settings → API Keys → 创建，得到 `lsv2_pt_...` 开头的 key；
3. 新建一个 project，名字建议 `yubei-agent-base`（对应 `LANGSMITH_PROJECT`）。

### 2.2 第一段：写配置到 `.env`

在 `.env` 追加（键名见 [`.env.example`](../.env.example) 末尾的注释块）：

```dotenv
LANGSMITH_TRACING=true
LANGSMITH_ENDPOINT=https://api.smith.langchain.com
LANGSMITH_API_KEY=lsv2_pt_你的key
LANGSMITH_PROJECT=yubei-agent-base
```

### 2.3 第二段：**必须再导出成进程环境变量**（这是最容易踩的坑）

`.env` 是给 `pydantic-settings` 用的，**不会被写进 `os.environ`**；
而 langsmith 读追踪开关走的是 `os.environ`（见 `langsmith/utils.py:139`，读 `LANGSMITH_TRACING`）。

所以每次开新终端跑 Agent 前要 export：

```powershell
# PowerShell（当前终端有效）
$env:LANGSMITH_TRACING="true"
$env:LANGSMITH_API_KEY="lsv2_pt_你的key"
$env:LANGSMITH_PROJECT="yubei-agent-base"

.\.venv\Scripts\python.exe -m cli.main ask "8月利润为什么比7月少"
```

> 想永久生效：`[Environment]::SetEnvironmentVariable("LANGSMITH_TRACING","true","User")`。
> **不要把 key 写进用户环境变量然后提交到任何地方**——`.env` 已在 `.gitignore` 里。

### 2.4 自检

```powershell
python scripts\check_tracing.py           # 只查配置，不发请求
python scripts\check_tracing.py --probe   # 真发一条 chain+tool 测试 trace
```

脚本会告诉你：变量读没读到、key 是不是还留着占位符、端点 TCP/HTTP 通不通。
`--probe` 只发 `selfcheck_chain` / `selfcheck_tool` 两个合成节点，**不含任何业务数字**。

### 2.5 看结果

在 <https://smith.langchain.com/> 的 `yubei-agent-base` 项目里打开任意一条 trace，
展开 `task` 节点就能看到 `ops_analyst` / `approval_analyst` / `profit_analyst` 的完整子链，
以及它们各自调用的工具（`query_metrics`、`report_profit_monthly`…）。

---

## 3. 可选：Langfuse 自托管（内网 / 数据不出境）

前置：Docker Desktop 跑起来（本机当前 `docker info` 报 `failed to connect to dockerDesktopLinuxEngine`，**daemon 未运行**）。

```powershell
git clone https://github.com/langfuse/langfuse.git
cd langfuse
docker compose up -d          # postgres + clickhouse + redis + minio + web + worker
# 等健康检查通过后打开 http://localhost:3000 建立 project
```

`.env`：

```dotenv
LANGFUSE_HOST=http://localhost:3000
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
```

**注意**：这一路不是零改动——Langfuse 对 LangChain 的接入要么用 `CallbackHandler`（要改
`services/asker.py:167` 加 `config={"callbacks": ...}`），要么走 OTel 端点（要装 OTel SDK）。
按当前「先只做接入、不改代码」的要求，**Langfuse 先不接**，留作备选。

---

## 4. 离线兜底：`agent_arch.html`（零外部服务）

即使追踪端点不可达，也能交代清楚架构：

```powershell
.\.venv\Scripts\python.exe scripts\export_agent_graph.py --open
```

产出：

- `var/viz/agent_graph.mmd` —— 主 Agent 的真实拓扑（`__tools = ls, read_file, write_file, edit_file, delete, glob, grep, execute, task`，一眼能看到 `task` 在这里）；
- `var/viz/agent_arch.html` —— 四层调用关系 + 三个子 Agent 的工具白名单，**mermaid 已本地化到 `api/static/mermaid.min.js`（3.5 MB），断网可渲染**。

脚本会打印「子 Agent 在图中吗 = 否（符合预期）」，避免有人误以为图画丢了节点。
它**不连模型、不跑推理**，只编译图。

---

## 5. 项目已有代码不受影响（已验证）

| 检查 | 结果 |
|---|---|
| `pydantic-settings` `extra="ignore"` 是否拦截新增 LANGSMITH_* 键 | ✅ 不拦截（`core/config.py:25`） |
| 不设任何 `LANGSMITH_*` 时追踪是否自动关 | ✅ `tracing_is_enabled() = False`，行为与接入前完全一致 |
| 是否改了 `graph/`、`services/`、`api/app.py` | ❌ 一行未动 |
| 新增文件 | `scripts/check_tracing.py`、`scripts/export_agent_graph.py`、`api/static/mermaid.min.js`、`var/viz/*` |

> ⚠️ **中文终端编码坑（已踩）**：PowerShell 默认 GBK 代码页，`check_tracing.py` 打印 `✅/❌`
> 会抛 `UnicodeEncodeError: 'gbk' codec can't encode character '\u2705'`。
> 脚本里已用 `sys.stdout.reconfigure(encoding="utf-8")` 钉死；若你在其它脚本里也输出 emoji，照抄这一行。

---

## 6. 当前环境实测（接入前必须知道）

| 项 | 状态 |
|---|---|
| `langsmith 0.16.9` 已安装 | ✅（`deepagents` 硬依赖，`wheels/` 里有 wheel） |
| `api.smith.langchain.com` TCP 443 | ✅ 可连接 |
| `api.smith.langchain.com` `/info` HTTP | ✅ 200（无需鉴权，链路完整） |
| `pypi.org` / `github` / `npm` / `jsdelivr` | ❌ `远程主机强迫关闭了一个现有的连接` |
| `unpkg.com` | ✅ 通（mermaid 就是从这里下的） |
| Docker daemon | ❌ 未运行（自托管 Langfuse 走不通） |

**结论**：LangSmith 这条链路是**通**的，只差一个 API key。拿到 key 后按第 2 节两段式开启即可，无需再装包。

---

## 7. 后续可选（真正需要改代码时才做）

前一轮讨论的第三个路线——用 `ToolMessage.artifact["checkpoint_ns"]` 自造投影层，
把子 Agent 调用轨迹回填到现有 `_answer.html`——**本轮不做**（要动 `graph/agent.py` 与 `services/asker.py`）。
等你要「不依赖外部服务、在页面里直出调用树」时再开工。
