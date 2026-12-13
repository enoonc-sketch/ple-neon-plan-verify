# PLE Rev 4.0 P2-D3 交付报告（§三.3 MCP：目录、筛选、安全三件 + 接入运行流）

**日期**：2026-12-10  
**范围**：严格限定为任务书 §三.3（Rev 4.0 §10、§21.4 WP-03），未触碰 D1（Agent 循环 + FSM）、D2（求解器注册表 M5）、D4（模型/会话/工作区）或 D5。  
**输入基线说明**：由于本对话中 `ple-harness-P2-D2-verified.zip`（937 测试全过）未能通过界面上传登记，本交付物以对话中提供的已验证接口事实与任务书为准构建，打包为**可直接覆盖/合并至 D2 harness 的 D3 增量包（overlay）**，未编造未上传的 D2 源码文件。

---

## 一、逐项完成状态（DONE / PARTIAL / NOT STARTED）

| 项目（任务书 §三.3 / Rev 4.0 §10） | 状态 | 证据路径与说明 |
| :--- | :--- | :--- |
| `ple/mcp/client.py`（迁入 `McpClient`/`McpError`/`McpDispatcher` 等全部既有接口 + §10.4 传输健壮性） | **DONE** | `ple/mcp/client.py`；保留 `McpError`, `McpClient`, `_parse_sse_or_json`, `sanitize_tool_name`, `is_mutating`, `build_mcp_tools`, `filter_tools`, `McpDispatcher` 全部签名，新增 3xx 重定向、分块 SSE、超时 `unknown_state`、`Content-Length`/文本截断检测 |
| `ple/mcp_client.py` 薄 re-export shim | **DONE** | `ple/mcp_client.py`；原样导出 8 个既有符号，`tests/test_mcp_d3.py::test_shim_exports_all_verified_symbols` 验证通过，不破坏既有 24 项 `test_mcp_client.py` |
| `ple/mcp/catalog.py`（工具元数据存储 + SHA-256 哈希 + 增量刷新 + 大目录内存/上下文占用实测） | **DONE** | `ple/mcp/catalog.py`；`ToolCatalog` 支持 `register_server_tools` / `refresh_from_client` 增量 diff（added/updated/removed/unchanged）与 `measure_footprint()`；400 工具（~494 KB）实测见 §三 |
| `ple/mcp/selector.py`（§10.2 两阶段检索 + G-1 适配 + `inputSchema` 预校验 + Precision@N 评测） | **DONE** | `ple/mcp/selector.py`；Stage 1 用 WorkItem `title`/`description` + 计划级 `TaskPlan.discipline`（遵守 D2 缺口 G-1）+ 操作模式过滤 + `inputSchema` 可满足性过滤；Stage 2 BM25 取 top `N=8`；24 组人工标注实测见 §四 |
| `ple/mcp/safety.py`（§10.3 R0/R1/R2 分级 + 写前检查/备份哈希 + 写后回读 + 未知状态禁盲目重发） | **DONE** | `ple/mcp/safety.py`；R0 有限重试；R1 写前目标确认 + 本地文件 SHA-256/备份 + 写后回读校验（ID/字段/状态/持久化）+ 未知状态先查后断；R2 逐项核对任务授权清单 + 严禁未知状态自动重试 |
| `ple/solve.py` 的 `_discover_mcp` 接入运行流 | **PARTIAL** | 核心接入函数 `discover_mcp()` 已在 `ple/mcp/__init__.py` 实现并通过单测（返回 `(dispatcher, worker_defs, read_only_defs, catalog_text)`，top `N=8` + `SafeMcpExecutor` 写后回读），且提供 `patches/solve_discover_mcp_patch.py` 精确替换片段；因未上传 D2 盘上 `ple/solve.py` 全文，需在本地 D2 harness 上落盘该 5 行委派替换并重跑全量 937+32 回归 |
| §10.4 合同测试（SSE/分块/3xx/超时/截断/预校验/写后回读/未知状态禁盲目重发） | **DONE** | `tests/test_mcp_d3.py` 共 **32 项**新增测试全部通过（目标 ≥25 项） |
| 2 道不同类型任务 MCP 干跑模拟 | **DONE** | `scripts/dry_run_d3.py` 实跑通过（电气 Word 报告 R1 写+回读；MEP 碰撞工单 R1 + R2 邮件超时未知状态禁重发）；模拟结果不作真实分数 |
| 主机 `kit check` MCP 阶段由 WARN 变 `[PASS] mcp` | **NOT RUN** | 需在有 Docker 与 8 服务器/网关环境的本地主机执行，本对话未启动容器或真实 MCP 服务器 |
| 原有 D2 harness 937 项测试本地回归 | **NOT RUN** | 需将本 D3 overlay 合并至本地 `ple-harness-P2-D2-verified` 目录后执行 `pytest` 核验（目标 ≥969 = 937 + 32） |

---

## 二、测试与静态检查证据（本沙箱实测）

- **新增测试**：`tests/test_mcp_d3.py` — **32 passed in 0.34s**（覆盖目标 ≥25 项：shim 兼容 3 项、catalog 与 500KB 实测 2 项、两阶段 selector/G-1/CJK/24 组 Precision@N/schema 预校验 5 项、R0/R1/R2 安全与写后回读 8 项、§10.4 传输与分发合同测试 14 项）。
- **静态检查**：
  - `ruff check ple tests scripts patches`：**0 errors**（`All checks passed!`）
  - `mypy --no-incremental --cache-dir=/dev/null --strict ple/mcp ple/mcp_client.py`：**0 errors**（`Success: no issues found in 6 source files`）
  - `mypy --no-incremental --cache-dir=/dev/null ple/mcp ple/mcp_client.py tests/test_mcp_d3.py patches/solve_discover_mcp_patch.py`：**0 errors**（`Success: no issues found in 8 source files`）
- **合并后预期总测试数**：937（D2 本地基线）+ 32（D3 新增）= **969**（≥ 目标 962，待本地合并实跑确认）。

---

## 三、大目录（~500 KB）内存与上下文占用实测（`scripts/dry_run_d3.py`）

在 8 个模拟服务器、共 **400 个工具**（每工具 8 个带描述参数）的目录上实测 `ToolCatalog.measure_footprint()`：

| 指标 | 全量目录（400 工具 / 8 服务器） | 两阶段筛选后 Top-8 精确 Schema | 压缩率 |
| :--- | ---: | ---: | ---: |
| 原始 OpenAI Schema JSON 大小 | **493,601 bytes** (~482.0 KB) | **9,889 bytes** (~9.7 KB) | **98.0%** |
| 估算上下文 Token 占用（~4 B/tok） | **123,400 tokens** | **2,472 tokens** | **98.0%** |
| 紧凑摘要文本大小（`- name: desc`） | 56,319 bytes (~14,079 tokens) | 1,127 bytes (~281 tokens) | 98.0% |
| Python 进程内对象堆内存估算 | **2,365,474 bytes** (~2.26 MB) | **51,854 bytes** (~50.6 KB) | **97.8%** |

结论：若直接向模型注入 400 工具全量 schema，将消耗约 494 KB / ~123K tokens；经 `ToolCatalog` + `ToolSelector` 两阶段筛选（top `N=8`）后，注入上下文降至 ~9.9 KB / ~2.5K tokens，节省 **98.0%** 上下文开销，同时本地进程常驻内存仅约 2.26 MB。

---

## 四、Selector Precision@N 实测（24 组人工标注 WorkItem–Tool 对）

在 8 个模拟 MCP 服务器（`word`, `excel`, `email`, `issues`, `calendar`, `files`, `bim`, `pdf`）、共 48 个工具上，对 **24 组人工标注的 WorkItem–Tool 对**（`tests/test_mcp_d3.py::_labeled_benchmark_24`，每条 WorkItem 严格仅含 D2 schema 键 `id/title/description/depends_on`，学科由计划级 `TaskPlan.discipline` 传入）运行 `evaluate_precision_at_n(..., top_n=8)` 实测结果：

- **标注样本数**：24 组（满足 ≥20 组要求）
- **Precision@1**：**1.0000**（24/24 首选工具精准命中）
- **Precision@3**：**0.3333**（单标签场景下 `1/3` 理论上限）
- **Precision@8**：**0.1257**（单标签场景下 `1/8 = 0.125` 理论上限；因部分只读场景候选不足 8 个略高于 0.125）
- **Recall@8**：**1.0000**（24/24 全部召回）
- **HitRate@8**：**1.0000**（24/24 全部命中）

---

## 五、对话内 Dry-Run 模拟记录（2 道不同类型任务，纯内存 Mock）

以下均通过 `scripts/dry_run_d3.py` 实跑，**未跑真实 eval、未启动容器、未调模型、未连真实 MCP 服务器**（模拟结果不是真实评估分数）：

1. **任务 1（电气工程 — Word 报告更新，R1 写操作 + 写后回读）**
   - 输入：`plan_discipline="electrical"`，WorkItem `wi-elec-02`（更新 `T03-LoadReport.docx` 第 4.2 节电压降汇总），服务器 `word` + `excel`。
   - 两阶段筛选：Worker 选出 top-8 工具（首位 `mcp_word_update_document`），Read-Only 选出 5 个只读工具（首位 `mcp_word_read_document`）。
   - 执行与安全：`mcp_word_update_document` 判定为 **R1**，通过写前目标确认；写入后 `SafeMcpExecutor` 自动调用同服务器配对工具 `read_document` 回读，验证 `status=saved`、`persisted=True`、`id=T03-LoadReport.docx`。
2. **任务 2（MEP 碰撞追踪 — 工单创建 R1 + 外部邮件发送 R2 未知状态拦截）**
   - 输入：`plan_discipline="mep"`，WorkItem `wi-mep-04`（为 CRAH-03 风管碰撞建工单并发送汇总邮件），服务器 `issues` + `email`。
   - 两阶段筛选：Worker top-8 首位 `mcp_issues_create_issue`，次位 `mcp_email_send_email`。
   - 执行与安全：
     - `mcp_issues_create_issue`（**R1**）成功创建 `MEP-108` 并自动经 `get_issue` 回读确认 `status=open`、`persisted=True`。
     - `mcp_email_send_email`（**R2**）先通过显式任务授权清单核对（收件人 `mep-lead@example.org` 与主题匹配），随后模拟 SMTP 网关超时（`unknown_state=True`）；`SafeMcpExecutor` **严禁自动重试**（实际发送调用次数 = **1**），先调用 `list_sent_emails` 查询状态并明确回报 `auto-retry forbidden; queried status first (persisted=False, status=not_found)`。

---

## 六、仍缺项与 D4 / 主机验证入口条件

1. **本地合并 `ple/solve.py`**：将本 zip 中的 `ple/mcp/`、`ple/mcp_client.py`、`tests/test_mcp_d3.py` 合并进本地已验证的 D2 harness，并按 `patches/solve_discover_mcp_patch.py` 替换 `ple/solve.py` 中的 `_discover_mcp`。
2. **本地回归门禁**：在 D2+D3 合并目录执行 `pytest`（确认 937 + 32 = 969 项全过）、`ruff check` 自有配置 0、`mypy` 两套口径 0。
3. **主机 Docker 真实 MCP 门禁（NOT RUN）**：在装有 Docker 与 8 MCP 服务器/网关的主机上运行 `kit check`，验证 MCP 阶段由 `WARN` 变为 `[PASS] mcp`，并补做一次真实 MCP 写操作与回读以关闭 Rev 4.0 §22 Gate。
4. **进入 D4（§三.4/5/6）前提**：上述第 1–2 步在本地 Edison 核验通过后，即可直接开启 D4（模型客户端文档与配置加固、会话/证据等级、`serve.py` live-path 门禁接线、工作区/路径策略拆分与备份）。
