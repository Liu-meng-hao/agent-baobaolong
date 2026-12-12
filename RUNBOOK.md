# 运行手册

> 提交物 2。列清**启动、接入、初始化、演示**步骤，说明**业务口径、关键架构取舍、
> AI 工具与人工验证**。
>
> 配套设计文档见 [`docs/00-底座总体设计说明.md`](docs/00-底座总体设计说明.md)。

---

## 1. 环境要求

| 项 | 要求 |
|---|---|
| Python | 3.12（3.11–3.13 均可） |
| 操作系统 | Windows / Linux / macOS |
| 网络 | 首次安装依赖需要；运行期需能访问所配模型 API |
| 磁盘 | 约 500 MB（含离线 wheel 包 95 MB） |

---

## 2. 启动（三步）

```powershell
# 1. 建环境并安装依赖（约 50 秒，用国内镜像）
py -3.12 -m venv .venv
$env:UV_CACHE_DIR = "$PWD\.tmp\uvcache"
$env:UV_CONCURRENT_DOWNLOADS = "4"
.\.venv\Scripts\uv.exe pip install --python .\.venv\Scripts\python.exe `
    -r requirements.txt --index-url https://pypi.tuna.tsinghua.edu.cn/simple

# 2. 配置模型（复制后填入你的第三方 API）
copy .env.example .env

# 3. 初始化并启动
.\.venv\Scripts\python.exe -m cli.main init
.\.venv\Scripts\python.exe -m cli.main serve
#    浏览器打开 http://127.0.0.1:8000
```

### 2.1 断网环境（离线安装）

```powershell
# 从已备好的 wheels/ 安装，完全不访问网络
python -m pip install --no-index --find-links wheels -r requirements.lock
```

`wheels/` 内含 108 个 wheel（约 95 MB），由 `scripts/download_wheels.py` 生成。

### 2.2 环境变量（`.env`）

| 变量 | 说明 | 示例 |
|---|---|---|
| `LLM_BASE_URL` | 第三方 OpenAI 兼容端点 | `https://xxx/v1` |
| `LLM_API_KEY` | API 密钥 | `sk-...` |
| `LLM_MODEL` | 默认主模型 | `deepseek-v4-pro` |
| `BUSINESS_NOW` | 统一业务时点 | `2026-09-16T08:30:00+08:00` |
| `PACK` | 领域包名 | `default` |
| `DB_PATH` | SQLite 路径 | `./var/agent.db` |

---

## 3. 接入数据

### 3.1 领域包结构

比赛当天**只改 `packs/<包>/`，底座代码一行不动**。

```
packs/default/
├─ pack.yaml            元信息、业务时点、角色与权限域
├─ sources.yaml         数据源、实体、关联键、时间语义、关联预期
├─ metrics/*.yaml       指标定义（公式 + 口径原文 + 权限域）
├─ skills/*/SKILL.md    技能（怎么回答）
├─ prompts/             提示词
├─ eval/                口径回归用例
└─ data/                素材（erp/ mes/ oa/ + 口径文档）
```

### 3.2 接入新素材的四个步骤

1. **放文件**：把 ERP/MES/OA 导出放进 `data/<源>/`；
2. **改 `sources.yaml`**：声明 `path`（glob）、`entities`（实体名/主键/时间字段）、
   `joins`（关联键）、`expect`（关联命中率预期）；
3. **改 `metrics/*.yaml`**：每个指标写清 `formula` / `time_field` / `window` /
   `rule_doc` / `scope`；
4. **跑体检**：`agentctl profile`，按报告修 `sources.yaml` 直到零错误。

### 3.3 数据体检

```powershell
python -m cli.main profile           # 人读表格，报告写入 var/profile.json
python -m cli.main profile --json    # 原始 JSON
```

体检五项：结构 · 主键 · 时间语义 · 脏数据 · 关联命中率。

**两个必须理解的设计**：

- **预期由领域包声明**：订单→出库命中率 70.8% 是**正常**的（并非所有订单都已发货）。
  体检器不拿固定阈值判异常，阈值写在 `sources.yaml` 的 `expect` 里；
- **时间分 `planned` / `actual`**：工序计划开工时间在未来天经地义，不算越界。

### 3.4 接口接入（MCP）

```powershell
agentctl mcp --transport stdio              # 本地子进程
agentctl mcp --transport http --port 9100   # 跨进程，演示「接模拟接口」
```

服务端暴露 **7 个只读工具**，**无写入工具**；身份在启动时用 `--role` 定，
工具参数不接受 role（否则权限是假的）。

客户端配置在 `config/mcp.yaml`。

---

## 4. 初始化与自检

```powershell
python -m cli.main init        # 建表：审计 / 快照 / 幂等 / 路由 / 口径版本 / 记忆
python -m cli.main version     # 核对依赖版本是否与锁定一致
python -m cli.main model list  # 列模型（含端点运行时发现）
python -m cli.main pack show   # 查看领域包配置
python -m pytest tests -q      # 全量自检（212 passed, 1 skipped）
```

冒烟 8 条对应 `docs/01` 第 9 节；若某条失败，先看该文档的坑位表。

---

## 5. 演示步骤（5 分钟脚本）

### 5.1 一键演示

```powershell
agentctl demo            # 8 步全流程（含 Agent，需网络）
agentctl demo --no-agent # 跳过 Agent 环节
```

八步依次是：业务时点 → 三张报表 → 快车道提问 → 权限拒绝 → 待办起草 →
推进时钟 → 改数据源 → Agent 归因。

### 5.2 页面演示（推荐给评审看）

| 步 | 操作 | 观察点 |
|---|---|---|
| 1 | 打开 `http://127.0.0.1:8000` | 顶栏：角色 · 业务时点 · 数据截至 · 数据版本 |
| 2 | 点「企业运营日报」 | 五个数分组展示；展开「明细」「口径依据」 |
| 3 | 点「企业利润月报」 | 营收涨、利润降；展开变动归因 |
| 4 | 提问框输入「昨天的发货情况」 | 标签显示「快车道（零模型）」，秒级返回 |
| 5 | 提问框输入「8月利润为什么比7月少」 | 标签显示「Agent」，展开工具调用轨迹 |
| 6 | 顶栏「推进 8 小时」 | 业务时点变化 |
| 7 | 顶栏切换为「普通员工（刘洋）」 | 报表区变「无可访问的报表」 |
| 8 | 员工身份提问「上个月利润多少」 | **明确拒绝**并说明缺哪个权限 |
| 9 | 员工身份提问「我有什么待办」 | 只返回本人待办（行级过滤） |
| 10 | 切回管理者，填待办表单 → 起草 → 确认 | 起草不写入；确认后才写入并返回编号 |

### 5.3 命令行演示

```powershell
python -m cli.main report ops --date 2026-09-15
python -m cli.main report approval --detail 10
python -m cli.main report profit --period 2026-08
python -m cli.main ask "昨天的发货情况"
python -m cli.main ask "8月利润为什么比7月少" --show-trace
python -m cli.main ask "上个月利润多少" --role employee --actor 刘洋   # 拒绝
python -m cli.main todo draft --title "核实发货差异" --owner 张建国 `
    --due 2026-09-18T18:00:00+08:00 --requirement "核对状态" --related SO-202609-0201
python -m cli.main todo confirm <草稿号>
python -m cli.main todo get OA-TD-2026-20001
python scripts/show_audit.py
```

### 5.4 万新电气包（wx）：补报 → 审签 → 发布 → 回查

```powershell
# 0. 准备：把演示库推到可演示状态（幂等，可反复执行；只写 var/agent.wx.db）
python -m cli.main --pack wx profile
python -m cli.main --pack wx daily seed --no-approve-source   # 补报并审核 12-02 A → 周报 9/10

# 1. 填报员：补报 → 提交（页面/命令行同一权限）
python -m cli.main --pack wx daily list --role line_a
python -m cli.main --pack wx daily draft --date 2026-12-02 --line A `
    --planned 612 --completed 598 --inspected 566 --qualified 549 --role line_a
python -m cli.main --pack wx daily submit --date 2026-12-02 --line A --role line_a

# 2. 主管：审核 / 退回（退回必须写理由，report_id 不变）
python -m cli.main --pack wx daily approve --date 2026-12-02 --line A --role supervisor
# python -m cli.main --pack wx daily return  --date 2026-12-02 --line A --reason "完工量不符" --role supervisor

# 3. 主管看实时数，并签发正式版
python -m cli.main --pack wx weekly --week 2026-12-02 --role supervisor
python -m cli.main --pack wx publish weekly --week 2026-12-02 --role supervisor
python -m cli.main --pack wx publish list --role manager

# 4. 管理者只读正式版：之后数据再变也不影响已发布版本
python -m cli.main --pack wx weekly --week 2026-12-02 --role manager

# 5. 越权与留痕（拒答 + 审计可查）
python -m cli.main --pack wx weekly --week 2026-12-02 --role line_a
python scripts/show_audit.py        # 查 permission.denied / report.publish

# 6. 制度检索（停用版默认排除；主管专用制度只有主管可查）
python -m cli.main --pack wx policy search 合格率 --role manager
python -m cli.main --pack wx policy show KN-01.1.2 --role line_a
python -m cli.main --pack wx policy list --role supervisor
```

页面路径与命令行一一对应：首页「日报补报与审签」卡片完成补报/提交/审核/退回，
「报表」区出周报/月报（管理者未发布时提示「暂无正式版」）。

---

## 6. 业务口径（唯一依据）

口径写在 `packs/<包>/data/交付与审批办理说明.md`，**发生冲突时以该文件为准**。

### 6.1 发货

| 概念 | 口径 |
|---|---|
| 已发货 | ERP 出库状态 = 「已出库」。MES 完工、质检结论**均不作为发货依据** |
| 计划发货 | 按 `planned_ship_date`（承诺发货日）归集，**不按订单创建日** |
| 当前可发货 | 工单已完工 **且** 存在合格质检 **且** 尚未出库 |
| 待核实 | ERP 已出库但 MES 未完工/无工单，或数量缺失 → **双值并列，不自动裁决** |
| 越界数据 | `order_date` 晚于业务时点 → 不计入当期，但需提示存在 |

### 6.2 审批

| 等级 | 判定 |
|---|---|
| 已超时 | `due_at < 业务时点` 且仍「审批中」 |
| 即将超时 | 距期限 **不足 4 小时** 且仍「审批中」 |
| 时限待核实 | `due_at` 为空 → **不推算默认期限**，不计入超时统计 |
| 已办结 | 已通过 / 已驳回 |

### 6.3 利润

| 指标 | 科目 |
|---|---|
| 营业收入 | 6001 主营业务收入 |
| 营业成本 | 6401 主营业务成本 |
| 经营费用 | 6601 + 6602 + 6603 + 6604 |
| 经营利润 | 营业收入 − 营业成本 − 经营费用 |

**只统计已结账月份**；未结账月份必须拒绝。变动必须分解到科目并追溯凭证。

### 6.4 通用四原则

1. **不补值**：缺失字段不得用默认值或推算值填充；
2. **不裁决**：跨源冲突并列展示；
3. **可追溯**：每个数字能追到源文件、源行、源单号；
4. **标时间**：任何展示都附「数据截至」时间。

---

## 7. 关键架构取舍

### 7.1 LLM 只做四件事

**听懂问题、解释原因、起草动作、复核数字。** 不负责算数。

报表是**函数**（输入确定→输出确定），Agent 是**策略**（同输入可能走不同路径）。
把函数写成策略，是拿不确定性换没有收益的灵活性。
所以三张报表用确定性技能子图，**不套 Agent**。

### 7.2 快车道与 Agent 分层

| 层 | 触发 | 延迟 | 成本 |
|---|---|---|---|
| 快车道（L0/L1） | 高频固定动作：三张报表、待办、时钟 | 1–2 秒 | 零 token |
| Agent（L3） | 追问、归因、口径解释、写动作 | 10–30 秒 | 数千 token |

验收会「推进时钟、改数据源重问、确认回查、切角色」——这些是**考动作**，
不能有概率让主 Agent 走岔，所以必须零 LLM。

### 7.3 口径只有一处真相

口径住**语义层 YAML**。运行时的新口径走「变更提案 → 人工确认 → 写 override」，
不写进记忆。原因：记忆和 YAML 双真相源，早晚互相矛盾。

### 7.4 记忆只存意图不存数值

> **记忆只存「意图、偏好、决策、指针」，绝不存「数值结果」。**

验收会「改数据源后重问」，任何把数字写进记忆的做法都会答出过期数字。

### 7.5 写动作的执行者是人

Agent 工具集里**只有 `oa_draft_todo`，没有 `oa_commit_todo`**。
模型只能起草并展示确认卡，必须由人执行 `todo confirm` 才写入。
这一步会多一次交互，但换来「授权确认」不可绕过。

### 7.6 权限三层一致

| 层 | 做法 |
|---|---|
| 数据层 | 编译期注入行过滤（`WHERE owner = $actor`）与列掩码 |
| 工具层 | 按角色裁剪工具白名单——Agent 物理上拿不到越权工具 |
| 报表层 | `ReportContext.require()`，页面/接口直调也要查 |

**三层都查，缺一层就是漏洞**（实测发现过：员工调 `/api/report` 曾能拿到利润）。

---

## 8. AI 工具与人工验证

### 8.1 使用的 AI 工具

| 工具 | 用途 | 说明 |
|---|---|---|
| DeepSeek V4 Pro（第三方 API，通过 OpenAI 兼容协议） | 主 Agent 规划、归因、起草 | 模型由用户在 `.env` 配置，可切换 |
| DeepSeek V4.1 Flash | 意图分类、数值校验（预留槽位） | 按功能选型，非单一模型 |

**未使用**：本地模型、RAG/向量库（素材仅 2–3 份短文档，全文进上下文更准）。

### 8.2 人工验证清单

自动化测试 **212 条**（`pytest tests -q`），分 12 个文件：

| 文件 | 守什么 |
|---|---|
| `smoke/test_01…08` | 依赖、持久化、Agent、工具、HITL 中断、MCP、DuckDB、服务 |
| `test_no_wallclock` | **架构守卫**：业务代码禁止 `datetime.now()` |
| `test_dataset` | 数据完整性 17 条（时间一致性、状态自洽、埋点数量） |
| `test_data_layer` | 领域包校验、data_version、参数化查询 |
| `test_semantic` | 指标分组、别名契约、时间语义、参数裁剪 |
| `test_reports` | 三张报表数字与期望值逐项一致、未结账月拒绝 |
| `test_policy_router` | 快车道路由、权限编译期否决、工具裁剪 |
| `test_write_closure` | 起草不写入、幂等、审计留痕 |
| `test_skills` | 渐进披露两级视图（清单不含正文） |
| `test_mcp` | 服务端无写入工具、身份边界 |
| `test_memory` | 铁律、权威性、草稿闸门、口径覆盖 |
| `test_web` | 页面与接口同权限 |

### 8.3 人工复核的三类结论

1. **三张报表数字**：与 `_manifest.json` 的 `expectations` 逐项比对，**全部一致**；
2. **口径歧义**：「已完工且通过质检」是否按统计日，题面未明确 →
   **两个口径都给**（当日 + 累计），不赌一个；
3. **数据缺失**：缺数量、缺办理期限的样本，逐一确认是「标注」而非「补值」。

### 8.4 曾被自动化测试抓到的真实缺陷

| 缺陷 | 后果 | 修正 |
|---|---|---|
| 报表层漏权限检查 | 员工调接口能拿到利润 | 加 `ctx.require()` |
| DB 连接多线程共享 | Agent 并行调工具报 `connection is busy` | 每次查询用 `con.cursor()` |
| 计划时间被当已发生 | 当天计划发货量恒为 0 | 字段级 `time_fields` |
| 业务时点与统计日混用 | 昨日发货量恒为 0 | `as_of` 与 `date` 分离 |
| 字符串型偏好注入崩溃 | 记忆注入直接抛异常 | 类型安全访问 |

---

## 9. 对照记录（提交物 3）

```powershell
agentctl bench --human "q1=180,q2=95,q3=420,w1=240"
```

生成 `var/bench.md`：

| # | 任务 | 人工耗时 | 人工入口 | 智能体耗时 | 智能体入口 | 结果 |
|---|---|---|---|---|---|---|
| q1 | 查昨日发货情况 | 180s | 3 系统入口 + 2 次核对 | 0.3s | 1 次 | 通过 |
| q2 | 查审批超时分级 | 95s | 1 入口 + 逐张核对 | 0.1s | 1 次 | 通过 |
| q3 | 查利润及变动归因 | 420s | 2 报表导出 + 手工计算 | 18.3s | 4 次 | 通过 |
| w1 | 创建待办并回查 | 240s | 2 入口 + 人工确认 | 18.8s | 4 次（含确认 1 次） | 通过 |

**合计：智能体 37.5s / 10 入口；人工 935s。**

三条可信口径：
1. 写动作的**人工确认计入智能体侧**（不能算作自动化）；
2. 人工侧**不省略核对**（跨系统比对计入入口）；
3. 人工耗时由现场实测填入，脚本不编造。

---

## 10. 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 装依赖卡住、CPU 高 | 用了官方 PyPI 源（14.7 KB/s） | 换清华镜像 |
| `create_agent` 报错 | `langgraph` 被升到 1.3+ | 锁回 `<1.3.0` |
| 报表数字全 0 | 时间字段语义错（planned 当 actual） | 检查 `sources.yaml` 的 `time_fields` |
| 中文输出乱码 | 控制台代码页非 UTF-8 | 已内置 `_ensure_utf8()`；若仍乱，`chcp 65001` |
| 切换角色后看到 403 | 这是**正确行为** | 该角色无此权限，换回管理者 |
| `todo confirm` 说「已存在」 | 幂等命中，同一事项只建一条 | 正常，返回的是原编号 |
| MCP stdio 连不上 | 受限环境禁管道 | 改用 `--transport http` |

---

## 11. 现场 6 小时时间表

基于本底座已就绪的前提，比赛当天的建议节奏：

| 时段 | 动作 | 产出 |
|---|---|---|
| 0:00–0:45 | 读题 + `agentctl profile` 体检数据 + 定口径 | 摸清字段与脏数据 |
| 0:45–2:00 | 写领域包：`sources.yaml` / `metrics/*.yaml` | 指标定义与口径原文 |
| 2:00–3:00 | 跑三张报表，对照体检出的问题逐项修 | 报表数字可解释 |
| 3:00–3:45 | 验证追问、待办闭环、权限切换 | 七条要求逐条过 |
| 3:45–4:30 | 页面打磨 + `agentctl demo` 彩排 | 演示脚本稳定 |
| 4:30–5:15 | `agentctl bench` 实测人工耗时 + 写说明 | 提交物 2 与 3 |
| 5:15–6:00 | 全量彩排 + buffer | 留出意外余量 |

**两条经验**：

1. **前 45 分钟一定要跑 `profile`**。人工摸数据要 40 分钟且容易漏，
   漏掉一个「已出库但无工单」，后面报表就会静默丢单；
2. **口径先定死再写报表**。口径改一次要重跑三张报表；
   先定死能让返工成本从小时级降到分钟级。

---

## 12. 交付物核对清单

提交前逐项打勾：

- [ ] `agentctl serve` 能起，页面能打开，三角色切换正常
- [ ] 三张报表都有数、有口径依据、有数据截至时间
- [ ] `agentctl demo` 完整跑通（含第 7 步「数据版本变化」）
- [ ] `agentctl bench` 已用现场实测的人工耗时重新生成
- [ ] `pytest tests -q` 全绿
- [ ] `wheels/` 完整（108 个），在干净环境验证过一次离线安装
- [ ] 提交物 1「可运行作品」、2「简要说明」（本文件）、3「对照记录」均已就位

---

## 13. 一句话总结

> **确定性的交给代码，不确定的交给模型，不可逆的留给人。**

- 取数、算数、口径、权限、审计 → **代码**（可复现、可追溯）
- 听懂、解释、起草、复核 → **模型**（能处理自然语言）
- 授权确认（写 OA、改口径） → **人**（这是红线，不能自动化）

这三条分工决定了整套架构的形状，也是本底座与其他实现最本质的区别。