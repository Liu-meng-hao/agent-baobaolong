# 09 · P4 MCP v1.0

> 代码：[`mcp_server/semantic_server.py`](../mcp_server/semantic_server.py) · [`tools/mcp_client.py`](../tools/mcp_client.py)
> 配置：[`config/mcp.yaml`](../config/mcp.yaml)　命令：`agentctl mcp`　测试：[`tests/test_mcp.py`](../tests/test_mcp.py)（16 条）

---

## 1. 为什么做 MCP

题面第 1 条允许「接模拟接口」。MCP 服务端就是那个标准化接口：

```
报表 / 追问 / 页面 / 外部 Agent
        │
        ▼
   同一套工具边界（MCP）
        │
        ├── 本仓库的语义层服务端
        └── 换成真实数据库 server（上层不动）
```

三个收益：

1. **工具边界标准化**：工具契约由协议定义，不依赖某个框架的装饰器；
2. **数据源可热替换**：换 server 不改调用方；
3. **可演示「接模拟接口」**：现场给评审看，工具是从一个独立进程来的。

---

## 2. 一个刻意的边界：服务端不暴露写入

服务端只有 7 个**只读**工具：

```
list_metrics · describe_metric · query_metrics
ops_daily_report · approval_daily_report · profit_monthly_report
session_info
```

**没有** `oa_draft_todo` / `oa_commit_todo`。

理由：写入必须走进程内的 HITL 闭环（草稿 → 人确认 → 幂等写入）。
把它做成「任何连上来的客户端都能调」的网络接口，等于把「授权确认」这条红线拆了。

`test_no_write_tools_exposed` 断言这三个工具不在服务端工具集里。

---

## 3. 身份在服务端启动时确定

```powershell
agentctl mcp --role employee --transport http --port 9100
```

**工具参数里不接受 `role`。** 如果让调用方自己声明角色，权限就是假的——
任何客户端都能声称自己是管理者。

正确模型是「**一个服务端实例 = 一个已认证主体**」。生产环境用请求头认证；
比赛现场用启动参数，足够。

`test_employee_server_denies_profit` 与 `test_employee_server_hides_metrics`
验证员工身份下：利润工具直接报越权，指标清单为空。

---

## 4. 传输方式

| 传输 | 用途 | 注意 |
|---|---|---|
| `stdio` | 本地子进程 | 某些受限环境禁止管道，会失败 |
| `http`（streamable-http） | 跨进程/跨机 | 推荐用于演示「接模拟接口」 |
| `sse` | 旧式推流 | 兼容用 |

```powershell
# 启动服务端
agentctl mcp --transport stdio
agentctl mcp --transport http --port 9100
```

---

## 5. 客户端：把外部 MCP 接进 Agent

`config/mcp.yaml`：

```yaml
servers:
  semantic:
    transport: http
    url: http://127.0.0.1:9100/mcp
    headers:
      Authorization: Bearer demo-token
```

```python
from tools.mcp_client import load_config, build_client_config, open_tools_sync

cfg = build_client_config(load_config()["servers"])
tools = open_tools_sync(cfg)     # → LangChain Tool 列表，可直接给 Agent
```

**默认配置是空的**（不接外部服务端），因为本进程内的工具已经覆盖全部能力。
MCP 是「可替换性」的保障，不是必需品——这个取舍要在答辩时讲清。

---

## 6. 配置校验

`build_client_config` 做显式校验，把错误提前到配置阶段：

| 错误 | 结果 |
|---|---|
| 未知 transport | `ValueError`，并列出可选项 |
| stdio 缺 command | `ValueError` |
| http 缺 url | `ValueError` |

而不是让它连到一半才崩。`test_client_config_*` 守着这四条。

---

## 7. 实测

```
启动 MCP 服务端：transport=stdio role=manager port=9100
server name: agent-base-semantic
tools: ['list_metrics', 'describe_metric', 'query_metrics',
        'ops_daily_report', 'approval_daily_report',
        'profit_monthly_report', 'session_info']
无写入工具：OK

session_info:
{"pack": "default", "role": "manager",
 "scopes": ["approval.read", "oa.write", "ops.read", "profit.read"],
 "as_of": "2026-09-16T08:30:00+08:00", "data_version": "b1ea71..."}
```

`query_metrics` 返回里带 `evidence`（业务时点、数据版本、数据截至），
与进程内工具完全一致——因为**两者共用同一套编译器**，不存在「接口和页面口径不同」的漂移。

---

## 8. 与 Skills 的分工

| | Skills | MCP |
|---|---|---|
| 管什么 | 模型**怎么回答** | 模型**能用什么工具** |
| 载体 | `SKILL.md`（文本） | 协议服务（进程/HTTP） |
| 换领域 | 改话术 | 换 server |
| 成本 | 按需加载 token | 一次调用一次往返 |
| 权限 | 不过滤（不含数据） | 启动时定身份 |

两者互补：Skills 提升回答质量，MCP 保障工具边界与可替换性。