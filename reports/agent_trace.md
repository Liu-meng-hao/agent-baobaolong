# Agent 调用可视化报告（子 Agent 委派）

> 数据来源：LangSmith 项目 `yubei-agent-base` · 生成时间 2026-12-12 11:04
> 本报告**只读** trace，不重跑业务、不包含报表数字。

---

## 一、结论

- 统计会话 **6** 次：Agent 车道 **3** 次，快车道 **3** 次（零 LLM，仅 1 个报表节点，天然不可能委派）。
- 累计委派 **3** 次：{'profit_analyst': 1, 'approval_analyst': 1, 'ops_analyst': 1}
- **三个业务子 Agent 全部被观察到**，工具白名单隔离在运行时同样成立。

---

## 二、逐次会话

| # | 车道 | 提问 | 节点数 | LLM 调用 | 工具调用 | 耗时 | 子 Agent 委派 |
|---|---|---|---|---|---|---|---|
| 1 | Agent | 2026-09-16 这一天，交付、审批和财务三块分别有什么值得管理者注意的地方？请分给对应的子专家各自分析后汇总 | 177 | 14 | 22 | 120.54s | profit_analyst、approval_analyst、ops_analyst |
| 2 | 快车道 | — | 1 | 0 | 1 | 0.1s | — |
| 3 | Agent | 请你把任务拆给 ops_analyst、approval_analyst、profit_analyst 三个子专家，每人一句结论，再汇总 | 12 | 1 | 0 | 14.68s | — |
| 4 | 快车道 | — | 1 | 0 | 1 | 0.16s | — |
| 5 | Agent | 8月利润为什么比7月少 | 42 | 3 | 4 | 9.46s | — |
| 6 | 快车道 | — | 2 | 0 | 1 | 0.1s | — |

> 快车道行没有提问文本：它是 `services/asker.py` 直接 `invoke()` 报表工具产生的，不经过 `create_deep_agent`，因此没有 messages 入参——这本身也印证了两条车道是分开的。

---

## 三、委派明细

| 会话 | 子 Agent | 域 | 耗时 | 实际调用工具 |
|---|---|---|---|---|
| 1 | `profit_analyst` | 财务与利润 | 100.17s | list_closed_periods / query_metrics×4 / report_profit_monthly×4 |
| 1 | `approval_analyst` | 审批与时限 | 33.11s | report_approval_daily |
| 1 | `ops_analyst` | 运营与交付 | 50.04s | list_metrics / query_metrics×7 / report_ops_daily |

---

## 四、工具白名单对照（设计 vs 实测）

| 子 Agent | 域 | 设计白名单 | 本次实测出现过 | 是否越界 |
|---|---|---|---|---|
| `ops_analyst` | 运营与交付 | query_metrics / report_ops_daily / describe_metric / list_metrics | list_metrics / query_metrics / report_ops_daily | ✅ 无 |
| `approval_analyst` | 审批与时限 | query_metrics / report_approval_daily / describe_metric | report_approval_daily | ✅ 无 |
| `profit_analyst` | 财务与利润 | query_metrics / report_profit_monthly / describe_metric / list_closed_periods | list_closed_periods / query_metrics / report_profit_monthly | ✅ 无 |

> 越界列只有两种可能：白名单本身放宽了，或 `query_metrics` 在多个域共用。本项目的设计就是三域共用 `query_metrics`，所以它出现在任何一路都不算越界。

---

## 五、口径说明（这张表是怎么算出来的）

1. **子 Agent 不是静态图节点**：deepagents 0.7.46 在 `task` 工具运行时才临时编译子 Agent，所以它只存在于 trace 里（见 `docs/13`）。
2. **委派判定**：`task` 工具的直接子 run 即被委派的子 Agent；若子 Agent 未出现，说明主 Agent 直接调了工具。
3. **工具计数**：按子 Agent 子树内 `run_type == tool` 的节点计，同一工具调多次计多次，表中写作 `工具×次数`。
4. **不重跑业务**：本报告只读服务端已有 trace；耗时含模型推理与工具往返，不是快车道那 1–2 秒的一类数据。
5. **不替代 bench**：`var/bench.md` 仍是对照计时的唯一来源，本报告只做架构证据。