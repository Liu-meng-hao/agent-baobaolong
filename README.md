# 通用智能体底座

面向「企业多源数据 + 报表 + 自然语言追问 + 定时推送 + 受控写入 + 权限审计」这一类赛题的通用底座。

> **设计定稿见 [`docs/00-底座总体设计说明.md`](docs/00-底座总体设计说明.md)**，本文件只讲怎么跑起来。

---

## 一句话

不是「一个会聊天的智能体」，而是**一个确定性的企业数据操作系统 + 一层受控的智能体外壳**。
报表、口径、权限、审计、幂等由代码保证；LLM 只负责听懂问题、解释原因、起草动作、复核数字。

---

## 快速开始

```powershell
# 1. 建环境（Python 3.12）
py -3.12 -m venv .venv

# 2. 装依赖（必须用国内镜像，官方源实测仅 14.7 KB/s）
$env:UV_CACHE_DIR = "$PWD\.tmp\uvcache"
$env:UV_CONCURRENT_DOWNLOADS = "4"
.\.venv\Scripts\uv.exe pip install --python .\.venv\Scripts\python.exe `
    -r requirements.txt --index-url https://pypi.tuna.tsinghua.edu.cn/simple

# 3. 配置（复制后填入你的第三方 API）
copy .env.example .env

# 4. 验证
.\.venv\Scripts\python.exe -m cli.main version
.\.venv\Scripts\python.exe -m cli.main init
.\.venv\Scripts\python.exe -m cli.main model list

# 5. 起服务
.\.venv\Scripts\python.exe -m cli.main serve
#   打开 http://127.0.0.1:8000
```

> 装依赖约 50 秒（解析 15.7 秒 + 下载安装）。若卡住不动，先看是不是用了官方源——
> 详细实测数据与三个坑见 [`docs/01`](docs/01-依赖与版本锁定清单.md) 第 8 节。

---

## 常用命令

| 命令 | 作用 |
|---|---|
| `agentctl version` | 打印各核心包版本，核对是否与锁定清单一致 |
| `agentctl init` | 初始化数据库表（审计 / 快照 / 幂等 / 路由 / 口径版本） |
| `agentctl model list` | 列出模型（含端点运行时发现）与当前槽位 |
| `agentctl model set <id>` | 切换主模型（落盘，重启仍生效） |
| `agentctl model reset` | 清除持久化选择，回到 `.env` 的 `LLM_MODEL` |
| `agentctl clock show` | 查看业务时点、统计日、快照前缀 |
| `agentctl clock advance --hours 8` | 推进演示时钟（验收用） |
| `agentctl clock set 2026-09-17T08:30:00+08:00` | 直接设定业务时点 |
| `agentctl pack list` / `pack show` | 查看领域包 |
| `agentctl profile` | **数据体检**：结构 / 主键 / 时间语义 / 脏数据 / 关联命中率（报告写入 `var/profile.json`） |
| `agentctl report ops` | **运营日报**：计划发货 / 已发货 / 当完工过检 / 当前可发货 / 待核实 |
| `agentctl report approval` | **审批监控日报**：当日新增·完成 / 待审批 / 即将超时 / 已超时 / 时限待核实 |
| `agentctl report profit` | **利润月报**：最近已结账月的营收·成本·费用·利润，含科目级变动归因 |
| `agentctl ask "…"` | **自然语言追问**：快车道优先（零 LLM），其余交 deepagents |
| `agentctl todo draft/confirm/get/list` | **OA 写入闭环**：起草 → 授权确认 → 幂等写入 → 回查 |
| `agentctl mcp --transport stdio\|http` | **启动 MCP 服务端**（只读工具，无写入） |
| `agentctl demo` | **一键演示剧本**：报表 · 快车道 · 权限 · HITL · 时钟 · 数据重取 |
| `agentctl bench` | **对照计时**：人工 vs 智能体，生成 Markdown 记录 |
| `agentctl memory …` | **记忆**：偏好 / 别名 / 经验草稿（草稿需人工采纳） |
| `agentctl rule …` | **口径变更提案**：提议 → 确认 → 写 override（版本化） |
| `agentctl serve` | 启动 Web 服务 |

> 完整操作手册见 [RUNBOOK.md](RUNBOOK.md)。

> CLI 也可用 `python -m cli.main <命令>` 调用。

---

## 目录结构

```
core/      配置 · 业务时钟 · 日志 · 存储 · 模型目录
data/      领域包加载 · DuckDB 引擎 · 数据体检 · 溯源对象
semantic/  指标定义 · QuerySpec · 编译器（spec → SQL + 参数 + 时间注入）
reports/   运营日报 · 审批监控日报 · 利润月报
api/       FastAPI 路由 + 页面模板
cli/       agentctl
packs/     领域包（比赛当天只改这里）
  default/data/   仿真数据包（ERP/MES/OA + 口径文档 + 期望值）
config/    models.yaml（模型目录与槽位）
scripts/   gen_dataset 造数 · check_dataset 体检 · run_metrics/run_reports 回归
tests/     冒烟 8 + 时钟 + 架构守卫 + 数据完整性 + 数据层 + 语义层 + 报表
docs/      设计文档
```

---

## 冒烟测试

```bash
.\.venv\Scripts\python.exe -m pytest tests -v
```

八条冒烟对应 [`docs/01-依赖与版本锁定清单.md`](docs/01-依赖与版本锁定清单.md) 第 9 节：

| # | 文件 | 验证内容 | 需要网络 |
|---|---|---|---|
| 1 | `smoke/test_01_imports.py` | 核心包可导入、版本在锁定区间 | 否 |
| 2 | `smoke/test_02_checkpointer.py` | SQLite 持久化 + 长期记忆 Store | 否 |
| 3 | `smoke/test_03_deepagent.py` | deepagents 主 Agent 回一句话 | **是** |
| 4 | `smoke/test_04_tool.py` | 工具契约（Pydantic 参数、描述、状态注入） | 否 |
| 5 | `smoke/test_05_interrupt.py` | HITL 中断与恢复 | 否 |
| 6 | `smoke/test_06_mcp.py` | MCP 客户端可构造 | 否 |
| 7 | `smoke/test_07_duckdb.py` | DuckDB 直读 JSON + 跨源 join | 否 |
| 8 | `smoke/test_08_health.py` | 服务健康检查与时钟接口 | 否 |

另有：

- `tests/test_clock.py` —— 业务时钟单测（推进、跨零点、重置、快照号）
- `tests/test_no_wallclock.py` —— **架构守卫**：扫描业务代码，禁止 `datetime.now()` / `date.today()`，确保「推进时钟」真的能影响所有结果
- `tests/test_dataset.py` —— **数据完整性 17 条**：时间一致性、状态自洽、8 类脏数据存在且数量受控、审批分级齐备、8 月利润确实下滑

未配置 API key 时，联网用例会自动 skip，其余用例照常跑。

---

## 仿真数据包

[`packs/default/data/`](packs/default/data/) 是底座的地面真值（2234 行，2026 年 3–9 月）：

```powershell
# 重新生成（固定种子，结果确定）
python scripts/gen_dataset.py --out packs/default/data

# 九段体检
python scripts/check_dataset.py
```

详见 [`docs/03-仿真数据包说明.md`](docs/03-仿真数据包说明.md)。三个要点：

1. **数据是推导出来的**：订单状态 ← 出库记录 ← 计划发货日，而非各自随机。否则会造出「已出库但没生产」这种不可能数据，把真异常稀释成噪音。
2. **故意埋入 8 类脏数据**：重复主键、数量缺失、跨源冲突、孤立订单、越界数据、已超时/即将超时/缺期限审批。全部登记在 `_manifest.json`，且有测试断言其数量。
3. **自带报表期望值**：`_manifest.json` 的 `expectations` 就是 P2 报表的回归基准，不接受「看起来对」。

---

## 数据体检（P1）

```powershell
python -m cli.main profile          # 人读表格 + 写 var/profile.json
python -m cli.main profile --json   # 原始 JSON
```

体检五项：**结构**（行数/列/类型）· **主键**（唯一性/空值）· **时间语义**（可解析/范围/越界）·
**脏数据**（空值率/重复率）· **关联命中率**（与领域包声明的预期比对）。

设计要点（详见 [`docs/04-P1数据层说明.md`](docs/04-P1数据层说明.md)）：

- **视图而非 COPY**：源文件是「实时表」，配合 `data_version` 哈希 → 数据一改缓存即失效。
  这是验收里「更新独立数据源后再次提问」的机制地基。
- **预期由领域包声明**：订单→出库 70% 命中率是正常的（并非所有订单都已发货），
  体检器不能拿固定阈值判它异常。所以在 `sources.yaml` 里写 `expect.min_coverage`。
- **时间分 `planned` / `actual`**：工序计划开工时间在未来天经地义，不算越界。

### 一个必须记住的 YAML 坑

`sources.yaml` 的关联字段**写 `keys`，不要写 `on`**：
YAML 1.1 把裸键 `on` 解析成布尔 `true`（`on`/`off`/`yes`/`no` 都是布尔同义词），
`on: [order_no]` 会变成 `{True: ['order_no']}`。加载器已兼容，但推荐 `keys`。

---

## 三张报表（P2）

```powershell
python -m cli.main report ops                     # 运营日报（默认统计日=业务时点当天）
python -m cli.main report ops --date 2026-09-15   # 指定统计日
python -m cli.main report approval --detail 10    # 审批监控日报 + 明细
python -m cli.main report profit                  # 利润月报（默认最近已结账月）
python -m cli.main report profit --period 2026-07 # 指定已结账月
```

每张报表都会：附**数据截至时间**与**口径依据**、标出需处理项、**冻结快照**。

设计要点（详见 [`docs/05-P2语义层与报表说明.md`](docs/05-P2语义层与报表说明.md)）：

- **报表不做计算**：计算全在语义层（`semantic/compiler.py`），报表只选指标、选窗口、拼结构。
- **指标按（实体, 窗口）分组**：订单/出库/工单粒度不同，塞进一条 SQL 会叉乘并互相过滤。
- **两个时间概念分开**：`as_of` 业务时点（固定）与 `date` 统计日（可变）。
  「看昨天」的上界是昨天 23:59:59，不是今天 08:30——否则昨日发货量恒为 0。
- **时间语义按字段判断**：`planned_ship_date` 是计划时间，天经地义可以晚于业务时点；
  当成已发生就会被挡掉，当天计划发货量恒为 0。
- **未结账月必须拒绝**：不给「差不多」的数。

当前三张报表的每一个数字，都与 [`packs/default/data/_manifest.json`](packs/default/data/_manifest.json)
的 `expectations` 完全一致。

---

## 自然语言追问（P3）

```powershell
python -m cli.main ask "今天的运营情况怎么样"        # 快车道，秒级，零 LLM
python -m cli.main ask "昨天的发货情况"              # 快车道，日期槽位自动解析
python -m cli.main ask "8月利润为什么比7月少" --show-trace   # Agent 车道，展示工具调用
python -m cli.main ask "我有什么待办" --role employee --actor 刘洋
python -m cli.main ask "上个月利润多少" --role employee --actor 刘洋   # 明确拒绝
```

设计要点（详见 [`docs/06-P3智能体编排说明.md`](docs/06-P3智能体编排说明.md)）：

- **四级漏斗**：L0 关键词 → L1 关键词+日期槽位 → L2 小模型分类（预留）→ L3 deepagents。
  高频固定动作走快车道，1–2 秒且 100% 可复现；问原因/口径/假设交给 Agent。
- **写动作与开放式提问一律交 Agent**：`派给/创建/改成` 与 `为什么/怎么算/如果` 都不走快车道。
- **子 Agent 的「多」是隔离**：`ops` / `approval` / `profit` 三个只读子 Agent，
  工具白名单决定了它们**想越权也没有素材**。
- **越权要明确拒绝**（不是「需要 Agent」），并写审计。

### 三个实测教训

1. **工具参数 schema 必须与函数签名严格一致**——schema 多一个字段，就多一条崩溃路径。
2. **DuckDB 连接不是线程安全的**：LangGraph 并行调用工具会触发
   `connection is busy with another call`。修正为每次查询走 `con.cursor()`
   （实测 8 线程 × 50 次并发 0 错误；新开 `:memory:` 连接则看不到已建视图）。
3. **提示词的「铁律」要能落到代码上**：真正保证「数字必须来自工具」的，
   是工具为取数唯一入口，而不是提示词措辞。

---

## OA 写入闭环（P5）

```powershell
# 自然语言起草（模型只能起草，不能提交）
agentctl ask "把 SO-202609-0201 的发货差异核实跟进派给张建国，9月18日前回复我"
# → 返回确认卡（关联对象/负责人/期限/处理要求）+ 草稿号

# 人工授权确认 —— 这一步才真正写入
agentctl todo confirm <草稿号>
# → 已创建待办：OA-TD-2026-20002

# 回查 / 列表
agentctl todo get OA-TD-2026-20002
agentctl todo list

# 审计留痕
python scripts/show_audit.py
```

设计要点（详见 [`docs/07-P5写入闭环与审计说明.md`](docs/07-P5写入闭环与审计说明.md)）：

- **智能体没有提交权**：agent 工具集里只有 `oa_draft_todo`，没有 `oa_commit_todo`。
  写动作的执行者是「人」，不是「模型」——这条红线不可绕过。
- **草稿必须落库**：确认是独立动作（可能隔很久、可能换会话），草稿放内存会丢。
- **幂等键 = 内容哈希**（不含时间戳）：重复确认、内容相同的新草稿，都返回**同一编号**。
- **待办编号从 20001 起**：与素材自带的 00001–00120 区分开，一眼看出哪条是本队写的。
- **拒答也留痕**：`permission.denied` 进审计，这是「受控」的证明。

---

## Skills 与 MCP（P4）

### Skills：渐进披露

[`packs/default/skills/`](packs/default/skills/) 下有 3 个技能（`ops_daily_report` /
`approval_sla_scan` / `profit_bridge`）。设计是**两级视图**：

- 系统提示里只放 `name + description`（一行一条）；
- 命中时才调 `load_skill` 取正文全文。

实测：问「利润为什么掉了」，模型轨迹是
`load_skill(profit_bridge)` → `list_closed_periods` → `report_profit_monthly`，
回答结构完全遵循技能里约定的「结论 / 三行分解 / 主导项 / 下一步」。

> 命门测试：`test_summary_excludes_body` 断言清单里**不含正文**——
> 一旦混进去，每轮都要付这份 token，渐进披露就名存实亡。

### MCP：工具边界标准化

```powershell
agentctl mcp --transport stdio             # 本地子进程
agentctl mcp --transport http --port 9100  # 跨进程，演示「接模拟接口」
```

- 服务端只有 **7 个只读工具**，**没有写入工具**——写入必须留在进程内走 HITL。
- **身份在服务端启动时确定**（`--role`），工具参数不接受 role。
  否则任何客户端都能声称自己是管理者，权限就是假的。
- 客户端配置在 [`config/mcp.yaml`](config/mcp.yaml)，默认留空（进程内工具已够用）。

详见 [`docs/08-P4-Skills渐进披露.md`](docs/08-P4-Skills渐进披露.md) 与
[`docs/09-P4-MCP说明.md`](docs/09-P4-MCP说明.md)。

---

## 页面与演示（P6）

```powershell
agentctl serve            # 打开 http://127.0.0.1:8000
agentctl demo             # 8 步演示剧本（--no-agent 可跳过 Agent）
agentctl bench --human "q1=180,q2=95,q3=420,w1=240"   # 对照记录
```

页面是 **Jinja2 + HTMX，零构建链**（改样式刷新即生效），htmx 已本地化到
`api/static/`，**断网可用**。

四个区块：三张报表（按角色动态出现）· 自然语言追问 · OA 待办闭环 · 能力边界。

### 核心设计：页面与接口共用同一套权限

所有 `/ui/*` 与 `/api/*` 走同一个 `current_session` 依赖：

| 场景 | 页面 | 接口 |
|---|---|---|
| 管理者 | 三张报表卡片 | `/api/report` 200 |
| 普通员工 | 「无可访问的报表」 | `/api/report` **403** |

**不是前端隐藏按钮，是服务端直接拒绝。** 换角色时非法值退到最小权限（employee），
不是最大权限——出错时给最大权限是最危险的默认值。

### 对照记录（提交物 3）

| # | 任务 | 人工 | 智能体 |
|---|---|---|---|
| q1 | 查昨日发货情况 | 180s / 3 入口 | 0.3s / 1 次 |
| q2 | 查审批超时分级 | 95s / 逐张核对 | 0.1s / 1 次 |
| q3 | 查利润及变动归因 | 420s / 手工计算 | 18.3s / 4 次 |
| w1 | 创建待办并回查 | 240s / 人工确认 | 18.8s / 4 次（含确认 1 次） |

**合计：智能体 37.5s / 10 入口；人工 935s。**
三条可信口径：写动作的人工确认计入智能体侧、人工侧不省略核对、
人工耗时由现场实测填入（脚本不编造）。

详见 [`docs/10-P6产品化交付说明.md`](docs/10-P6产品化交付说明.md)。

---

## 模型配置

`config/models.yaml` 定义**目录**（展示名、用途）与**槽位**（哪个模型干哪件事）：

```yaml
slots:
  primary: deepseek-v4-pro        # 主 Agent / Analyst / Operator
  router: deepseek-v4.1-flash     # L2 意图分类、槽位抽取
  verifier: deepseek-v4.1-flash   # 数值 grounding 校验
  fallback: deepseek-v4-flash     # 降级
```

- 代码里**只引用槽位名**，不写死模型 id；
- 启动时调第三方 `/models` 端点做运行时发现：端点决定「能不能用」，`catalog` 决定「怎么展示」；
  发现结果缓存 5 分钟（失败也缓存），避免端点不可达时每个请求都等一次超时；
- 页面下拉或 `agentctl model set` 可切换主模型，切换会记审计；
- 选择落 `var/model_state.json`，**优先级：yaml `slots` < `.env` 的 `LLM_MODEL` < 用户选择**；
  要回到 `.env` 用 `agentctl model reset`。切换只影响 Agent 车道的解释与归因，不改变报表数字。

---

## 已知事项

- **网络**：`pypi.org` 索引 79 KB/s、`files.pythonhosted.org` 仅 **14.7 KB/s**，装依赖必须用国内镜像（清华 820 KB/s 稳定，USTC 1.9 MB/s 但并发高会 429）。官方源的慢会伪装成「依赖解析卡死」，别被误导。
- **中文文件编码**：不要用 PowerShell 的 `Get-Content -Raw` + `Set-Content` 改 `.yaml`/`.md`（会按本地代码页解码，中文全毁）。用编辑器保存为 UTF-8 无 BOM，或直接用工具写入。
- `deepagents` 会把 `langchain-anthropic` 与 `langchain-google-genai` 作为**硬依赖**装进来，即使只用 OpenAI 兼容协议。这是包元数据决定的，不要尝试卸载。
- `langgraph` 必须锁在 `>=1.2.25,<1.3.0`：上界由 `langchain 1.5.2` 决定，下界由 `deepagents 0.7.46` 决定。升级到 1.3 会让 `create_agent` 坏掉。
- 长期记忆 `SqliteStore` 已实测存在（`langgraph.store.sqlite`），无需降级到 `InMemoryStore`。

---

## 当前进度

| 阶段 | 状态 |
|---|---|
| **P0 骨架**（配置/时钟/日志/存储/CLI/服务/领域包契约/冒烟） | ✅ **完成** |
| **P1 数据层**（领域包加载 / DuckDB 引擎 / 数据体检 / 溯源对象） | ✅ **完成**（20 passed） |
| **P2 语义层 + 三张报表**（编译器 / 运营日报 / 审批日报 / 利润月报 / 快照） | ✅ **完成**（38 passed，数字与期望值全一致） |
| **P3 智能体编排**（快车道漏斗 / 权限策略 / 工具层 / 子 Agent / 自然语言追问） | ✅ **完成**（29 passed） |
| **P5 写入闭环与审计**（起草 → 确认 → 幂等写入 → 回查 + 留痕） | ✅ **完成**（19 passed） |
| **P4 Skills 渐进披露**（3 个技能，清单/正文两级视图） | ✅ **完成**（13 passed） |
| **P4 MCP**（只读服务端 + 客户端配置） | ✅ **完成**（16 passed） |
| **P6 产品化**（双角色页面 / 一键演示 / 对照计时） | ✅ **完成**（25 passed） |
| **P5 剩余：记忆与口径变更提案**（4 命名空间 / 草稿闸门 / 语义层 override） | ✅ **完成**（23 passed） |
| **离线 wheel 包**（108 个 / 95.5 MB，已验证离线安装） | ✅ **完成** |
| **运行手册**（提交物 2） | ✅ **完成** → [RUNBOOK.md](RUNBOOK.md) |

当前测试总量：**235 passed, 1 skipped**。

---

## 这个底座是什么

> **不是「一个会聊天的智能体」，而是「一个确定性的企业数据操作系统 + 一层受控的智能体外壳」。**

一句话拆开看：

| 部分 | 谁来做 | 为什么 |
|---|---|---|
| 取数、算数、口径 | **代码** | 报表是函数，输入确定就该输出确定 |
| 权限、审计、幂等 | **代码** | 写在提示词里的约束可以被绕过 |
| 听懂问题、解释原因、起草动作、复核数字 | **模型** | 这是它真正擅长的事 |

模型全程**碰不到 SQL、碰不到数据库**。它能做的只有「选哪个指标、哪个统计日、哪个维度」，
剩下的交给编译器。所以同一个问题问两次，答案一定相同。

---

## 六条贯穿全局的硬约束

这些不是风格偏好，是「错了就会扣分」的地方：

| # | 约束 | 落地方式 |
|---|---|---|
| 1 | **时间只有一个来源** | `BusinessClock`，架构守卫扫描禁止 `datetime.now()` |
| 2 | **口径只有一处真相** | 语义层 YAML，运行时改动走 override（带版本） |
| 3 | **缺失就是缺失** | `MetricValue.value` 可为 `None`，类型层面不许补 0 |
| 4 | **冲突不裁决** | 跨源矛盾双值并列，标「待核实」 |
| 5 | **写动作由人执行** | Agent 有 `oa_draft_todo`，**没有** `oa_commit_todo` |
| 6 | **权限三层都查** | 数据层 SQL 行过滤 · 工具层白名单 · 报表层 `require()` |

第 6 条是被实测抓出来的：员工调 `/api/report` 曾能拿到利润数据，
因为权限只在工具层查了。补上报表层才闭环。

---

## 换一个领域要改什么

**只改 `packs/<包>/`，底座代码一行不动。**

```
sources.yaml   → 数据源、实体、关联键、时间语义
metrics/*.yaml → 指标公式 + 口径原文 + 权限域
skills/        → 怎么看问题、怎么回答
data/          → 素材
```

拿到新素材后的顺序是：放文件 → 改 `sources.yaml` → 改 `metrics` →
跑 `agentctl profile` → 按报告修到零错误 → 跑报表对照期望值。

**复用性怎么验证**：赛前用一个完全不同的领域（如医院门诊、物流仓储）造一份数据，
只用领域包跑通三张报表——跑得通，底座才算合格。

---

## 快速导航

| 我想… | 去看 |
|---|---|
| 跑起来 / 演示 | [RUNBOOK.md](RUNBOOK.md) |
| 理解整体设计 | [docs/00-底座总体设计说明.md](docs/00-底座总体设计说明.md) |
| 接入自己的数据 | RUNBOOK 第 3 节 + [docs/04-P1数据层说明.md](docs/04-P1数据层说明.md) |
| 改口径 | RUNBOOK 第 6 节 + `packs/default/data/交付与审批办理说明.md` |
| 看三张报表怎么算的 | [docs/05-P2语义层与报表说明.md](docs/05-P2语义层与报表说明.md) |
| 看 Agent 怎么编排的 | [docs/06-P3智能体编排说明.md](docs/06-P3智能体编排说明.md) |
| 看对照数据怎么来的 | [docs/10-P6产品化交付说明.md](docs/10-P6产品化交付说明.md) + [var/bench.md](var/bench.md) |

---

## 已知边界

诚实比完美更重要。当前**未做**的：

| 项 | 影响 | 说明 |
|---|---|---|
| L2 小模型分类器 | 低 | 快车道与 Agent 之间是硬跳转，模糊表述会落到 Agent（更慢但不影响正确性） |
| 记忆接入页面 | 低 | 记忆与口径提案目前只在 CLI 可用 |
| 三层 RBAC 输出层 | 低 | 前两层 + 报表层已足够，输出后置过滤属纵深防御 |

三项都不影响题面七条要求的完整性，只是体验与深度的增量。
