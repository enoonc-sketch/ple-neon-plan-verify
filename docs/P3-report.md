# P3 阶段总报告

> 状态说明：本报告为 P3 最终站（P3-D6）收口总报告，由 NEON 起草、Edison 核对填实。本地与云端数字均为 Edison 实测（见 §2），本文不编造任何测试或评测数字。

## 1. P3 六站完成度总览

| 站点 | 主题 | 状态 | 核心证据路径 | 备注 / 遗留说明 |
|---|---|---|---|---|
| P3-D1 | 证据台账与基础验证链路 | DONE | `ple/engineering/ledger.py`, `ple/quality/requirement_mapper.py`, `ple/quality/verifier.py`, `ple/planner/dag.py`, `ple/planner/budget.py` | 需求映射、IndependentVerifier 与 FSM 骨架落地；P3-D6 补齐 `verify_anchor` + `inject_repair`、BudgetManager 驱动 `until/time_for`、legacy 路径接入 IndependentVerifier。 |
| P3-D2 | 计算重放、量纲与四要素容差 | DONE | `ple/engineering/tolerance.py`, `ple/engineering/controlled_run.py`, `ple/engineering/calculation.py`, `ple/engineering/calc_runner.py`, `docs/P3-D2-report.md` | 四要素容差（无 0.5% 默认、近零量须 `abs_tol`、标准容差须 `standard_source`）已完成，并在 P3-D6 接入 `calc_runner.py`。 |
| P3-D3 | 确定性工程求解器注册表 | DONE | `ple/solvers/`（`list_solvers()` 现有 14 项全部 `REGISTERED`：T02/T03/T12/T13/T14/T19/T21/T22/T23/T24/T25/T27/T28/T29） | 覆盖电气、土建、机械/消防、结构四学科；T19 真实图纸路径长度实测尚未在真实容器跑通。 |
| P3-D4 | 视觉核心与多模态接线 | PARTIAL | `ple/quality/vision.py`, `ple/tools.py`, `ple/agent.py` | 确定性核心（`probe_image`/`make_overview`/`crop_roi`/`compare_readings`/`usable_values`/`image_content_part`/`capability_probe_messages`/`score_readings`）及 `read_drawing`/`shorten` 多模态接线与 Pillow 缺失降级已完成；**真实视觉盲测 NOT RUN**。 |
| P3-D5 | 多路径判定、五维 Critic 与仲裁 | DONE | `ple/quality/multipath.py`, `ple/quality/critic.py`, `ple/quality/arbitration.py`, `tests/test_p3_d5_critic_arbitration.py` | 五维 Critic（43 标志）、异构多路径判定与三层分歧仲裁落地；P3-D6 已将 `decide_multipath` 日志接进 `ple/solve.py` 仲裁段（仅记录，不跳过仲裁；跳过属 P4 行为变更）。 |
| P3-D6 | 交付验证、上下文与成本、集成收口 | DONE（实现级） | `ple/quality/deliverable_check.py`, `ple/quality/run_manifest.py`, `ple/quality/context_guard.py`, `ple/engineering/calc_runner.py`, `ple/solve_wiring.py`, `ple/tools.py`, `ple/agent.py`, `ple/solve.py`, `tests/test_p3_d6_delivery_context.py` | 交付物按类型深验证（含 XLSX 公式无缓存判 PARTIAL、Email 持久化证据校验）、RunManifest 红线与十类失败分类、工具过滤/注入扫描、三项遗留收口全部完成；端到端 8 题实跑属 P4（NOT RUN）。 |

## 2. 测试与静态检查核验（本地实测）

- 全量本地测试：**1182 passed, 1 skipped, 22 subtests passed**（D5 基线 1164 通过 + 1 跳过，一个未掉，+18 与 D6 新增一致）。
- 云端 ple-test-1 复核（2026-12-12）：整包 md5 吻合，新测试 18/18，全量 **1183 passed, 0 skipped, 22 subtests**，ruff 0，mypy 双口径均 0（299 文件）。首轮云端 1 个失败为打包中文文件名编码损坏（task_books 读不出），已用 Python zipfile 重打整包后复核全过；本地 1 skipped 为 root 下 chmod 用例，云端非 root 正常跑过。
- `ruff` 静态检查（`ruff check ple tests`，自有配置）：**0，All checks passed**。
- `mypy` 双口径类型检查（自有配置 / `--explicit-package-bases --ignore-missing-imports`）：**均 0，299 source files**（D5 时 295，+3 个新模块与新测试 4 文件）。
- D6 新增单元测试 `tests/test_p3_d6_delivery_context.py`：18 项，本地实跑 18/18 通过，已并入全量基线。
- P3 累计新增测试 **116** 个（D1 19 + D2 34 + D3 13 + D4 15 + D5 17 + D6 18），超过任务书目标（新增 ≥60、总 ≥1112）。
- `taskbridge.py` SHA-256 不变（`2f15766091ff1be44d58128d690177c7756c75e06650a46f706533e6b31b12a6`）；`submission.yaml` 的 `model_api` 仍为 `google-cloud/gemini-4-neon`。
- **DAG 节点数核对（已确认）**：`build_work_dag_from_plan` 新增真实 `verify_anchor`（`phase="VERIFY"`）节点、`_on_execute` 跳过 `VERIFY` 节点后，全量回归 1182 通过，既有 DAG/FSM 用例无一被打破。

## 3. 8 个代表任务锁定表

29 题学科划分：T01–T09 电气、T10–T18 土建、T19–T25 机械/消防、T26–T29 结构。已知总体评分类型分布为 checks 12 题、rubric 14 题、checks-judge 3 题（其中已知 T02 为 rubric，T09/T10/T26 为 checks-judge）。

| 题号 | 学科 | 评分类型 | 锁定理由 |
|---|---|---|---|
| T02 | 电气 | rubric（已知） | REGISTERED 求解器；rubric 型唯一已知样本 |
| T09 | 电气 | checks-judge（已知） | 高风险电缆载流量计算；checks-judge 样本 |
| T10 | 土建 | checks-judge（已知） | 基础比选；checks-judge 样本 |
| T14 | 土建 | 待官方清单核对 | REGISTERED 沉降求解器；高风险岩土计算 |
| T19 | 机械 | 待官方清单核对 | REGISTERED 路由求解器；纯图片输入，视觉高风险 |
| T24 | 机械 | 待官方清单核对 | REGISTERED LCCA 求解器；造价数值敏感 |
| T26 | 结构 | checks-judge（已知） | EOR 审查改图；图纸密集 |
| T27 | 结构 | 待官方清单核对 | REGISTERED 风荷载求解器；规范版次敏感 |

**覆盖核对**：
- 学科覆盖：四学科各 2 道（电气 T02/T09、土建 T10/T14、机械 T19/T24、结构 T26/T27）。
- 已知评分类型覆盖：checks-judge 3 道全含（T09/T10/T26）、rubric 1 道（T02）。
- 求解器覆盖：REGISTERED 5 道（T02/T14/T19/T24/T27），满足 ≥3。
- 高风险计算/视觉覆盖：T09/T14/T19/T27 共 4 道，满足 ≥2。
- **checks 型覆盖说明**：12 道 checks 题具体题号清单本规格未提供；checks 型具体题号待官方清单核对，8 道中待核对的 4 道（T14/T19/T24/T27）大概率含 checks 型，正式锁定进入 P4 前须对照官方清单逐题核对，当前不将其记为已确认。

## 4. 三道代表任务 Dry-Run 模拟（流程推演）

> **声明**：以下三道推演仅为基于当前代码路径的纸面 dry-run 模拟，用于验证模块衔接逻辑，**不是真实容器评测运行，不产生也不代表任何分数（全部 NOT RUN）**。

### 4.1 T14（土建 — 高风险岩土沉降计算）

1. **parser**：`parse_instruction` 提取土层参数、荷载条件、沉降限值与交付文件要求（报告 + 计算表）。
2. **requirements**：`compile_requirements_and_coverage` 将每条强制性要求映射为 `ExecutableRequirement`；若存在未映射的强制要求，`block_plan_if` 阻断计划进入执行。
3. **DAG**：`build_work_dag_from_plan` 构建岩土参数整理、沉降求解、结果汇总等 `WORK` 节点，并在末尾挂载 `verify_anchor`（`phase="VERIFY"`）。
4. **budget**：`build_capped_budget_manager` 按 0.10/0.65/0.17/0.08 切分（FINALIZE 上限 300s），`until`/`time_for` 统一由 `BudgetManager` 驱动。
5. **registry**：`list_solvers()` 命中 `REGISTERED` 沉降求解器，生成带 `solver-` 前缀的计算记录写入台账，并用独立脚本作为计算复核。
6. **MCP**：按 `tools_for_work_item` 裁剪工具目录（始终保留 `bash`）；工具输出经 `wrap_tool_output` 防注入检查后再截断。
7. **多路径 / Critic / 仲裁**：`calc_runner` 通过 `tolerance.py` 四要素容差重放（近零沉降须提供 `abs_tol`）；`decide_multipath` 记录 `required=True`；`solver-` 记录由 `IndependentVerifier` + 五维 `UnifiedCritic` 审查，非 `solver-` 同量双路径进入 `arbitrate_calculations` 并输出 `arbitration: N pair(s)`。
8. **交付验证**：`verify_deliverable` 检查 DOCX 章节与 XLSX 双模式公式缓存（无缓存公式逐格点名判 `PARTIAL`）；若 `IndependentVerifier` 发现失败，`_on_repair` 调用 `dag.inject_repair(repair_node, "verify_anchor")` 触发修复闭环。
9. **done**：`trace_finalize_gate` 校验所有强制 `RequirementTraceRow` 与交付状态，禁止夸大终稿；`build_final_message_v2` 输出四段式诚实终稿，`build_manifest` 落盘不含原文的元数据与 SHA-256 哈希。

### 4.2 T19（机械 — 纯图片输入与路由计算，视觉高风险）

1. **parser**：识别纯图片图纸输入、路由起终点与避障约束，标记高视觉风险与未决图纸尺度问题。
2. **requirements**：将图纸读数确认、路由路径输出与交付文件映射为强制检查项，禁止凭模型自评直接放行。
3. **DAG**：按“图纸概览与 ROI 裁剪读数 → 双视角复核 → 路由求解 → 交付生成”建立依赖链，末端接 `verify_anchor`。
4. **budget**：按 `BudgetManager` 分配 WORK 与 VERIFY 预留，保证多轮读图与验证不挤占 FINALIZE 窗口。
5. **registry**：命中 `REGISTERED` 路由求解器；仅在 `vision.usable_values` 输出 `confirmed` 字段后才允许进入下游求解。
6. **MCP**：`read_drawing` 命中图片扩展名时通过 `vision.make_overview` + `image_content_part` 返回 `[text_part, image_part]`（Pillow 缺失自动降级文本）；`agent.shorten` 跳过多模态 `list` 内容避免崩溃，时间提示以 text part 追加。
7. **多路径 / Critic / 仲裁**：`decide_multipath` 因 `is_key_numeric` / 视觉风险记录 `required=True`；`UnifiedCritic` 与 `IndependentVerifier` 核查图纸证据定位，禁止以多数票替代物理读数证据。
8. **交付验证**：`verify_deliverable` 对输出图纸/表格/报告执行真实结构检查（如 DXF `ENTITIES`/`LAYER`/`$INSUNITS` 或 PDF 头与页数），抽不到文本诚实判 `PARTIAL`。
9. **done**：经 `trace_finalize_gate` 放行后输出四段式终稿，并将视觉降级或未确认项如实写入 `Limitations / Not completed` 及 `RunManifest`（失败/受限必归类，如 `VISION_READ`）。

### 4.3 T27（结构 — 风荷载计算，规范版次敏感）

1. **parser**：提取建筑几何、重要性类别、风速与规范版次要求（防止混用不同版次系数）。
2. **requirements**：将规范版次引用、风压/基底剪力计算及交付章节映射为可执行谓词。
3. **DAG**：构建“规范条款核对 → 荷载求解 → 表格与计算书生成 → `verify_anchor`”有向无环图。
4. **budget**：`BudgetManager` 统一管控阶段准入与 `until`/`time_for` 倒计时阈值，无截止时间任务保持 6h 默认上限与旧无期限语义。
5. **registry**：命中 `REGISTERED` 风荷载求解器；规范条款检索结果登记至证据台账（`EvidenceRef`）。
6. **MCP**：`lookup_code` 与文件读取输出全部经 `wrap_tool_output` 扫描，正常规范条文不误报，祈使式注入加不可信头。
7. **多路径 / Critic / 仲裁**：`calc_runner` 使用四要素容差重放（若采用标准容差必须带 `standard_source`，缺失即判 `mismatch` 不崩溃）；`arbitration` 保留 `kip`/`psf` 等 `unit_context` 分歧定位，`decide_multipath` 记录日志。
8. **交付验证**：`verify_deliverable` 校验计算书与汇总表（XLSX 关键单元格回读比对、公式缓存检查、DOCX 章节命中）；若走 legacy 单对话路径，也会在模型 VERIFIER 循环前先执行 `IndependentVerifier` 并记录 `verification (legacy): ...`。
9. **done**：`trace_finalize_gate` 校验通过后生成四段式终稿与 `RunManifest`（含交付物 SHA-256 与指标计数）。

## 5. 两档 Gate 状态界定

| Gate 档位 | 目标范围 | 当前状态 | 判定依据 |
|---|---|---|---|
| **实现级 Gate（P3 收口）** | 代码模块完整、静态检查与全量单测通过、核心红线与配置锁定 | **DONE（本地+云端实测锁定）** | 1. P3-D6 新增模块与接线全部落盘，新增 18 项单测本地 18/18 通过；<br>2. `taskbridge.py` 字节未动（SHA-256 `2f15766091ff1be44d58128d690177c7756c75e06650a46f706533e6b31b12a6`）；<br>3. `submission.yaml` 的 `model_api` 未动；`config.py` 预算切分（0.10/0.65/0.17/0.08）未动；`pyproject.toml`/`uv.lock` 无新增依赖；<br>4. 全量本地测试 1182 passed, 1 skipped, 22 subtests；ruff 0；mypy 双口径均 0（299 文件）；P3 累计新增 116 个测试。云端全量 1183 passed。 |
| **§22 Gate（端到端真实评测）** | 8 道代表任务在真实任务容器与官方评测链路下端到端跑通并产出真实指标 | **NOT RUN（P4 阶段执行）** | 尚未在真实容器与官方评测环境中运行 8 道代表任务；本报告所有 dry-run 均为流程推演，不计入 §22 Gate。 |

## 6. 当前仍缺项（按已知事实列出）

1. **§22 8 道代表任务真实运行**：**NOT RUN**（待 P4 执行）。
2. **§22 真实 MCP 写入验证**：**NOT RUN**（当前仅有本地单测与 `verify_email_state` 持久化证据门禁，未在真实 MCP 服务中验证写入持久化）。
3. **视觉盲测**：**NOT RUN**（`vision.py` 与多模态消息链路已接线，但真实模型在盲测集上的识图准确率尚未实测）。
4. **T19 路径长度实测**：真实图纸尺度读取与路由路径长度端到端精度尚未在真实容器验证。
5. **独立检索模块**：尚未建设独立规范/文档检索模块，当前仍依赖 `lookup_code` 的 `grep` 搜索。
6. **`kit check` 真实会话验证**：**NOT RUN**。
7. **checks 型 12 题官方清单核对**：8 道代表任务中 T14/T19/T24/T27 的评分类型待对照官方清单核实。
8. **多路径按需跳过仲裁**：当前 `decide_multipath` 仅在 `ple/solve.py` 中记录日志，`required=False` 时仍执行既有仲裁，按需跳过留待 P4 评估行为影响后开启。

## 7. P4 入口条件

1. 云端 ple-test-1 全量复核已完成（1183 passed，见 §2）；P4 入口为 8 道代表任务真实运行与 checks 型题号官方核对。
2. 核对官方 29 题评分类型清单，确认 8 道代表任务对 `checks`、`rubric`、`checks-judge` 三类评分的完整覆盖并正式锁定任务名单。
3. 复核硬约束锁：确认 `taskbridge.py` SHA-256、`submission.yaml`、`config.py` 预算切分、`pyproject.toml`/`uv.lock` 均未发生非预期变更。
4. 就绪真实评测容器、MCP 写通道与多模态模型凭据，启动 P4 首轮 8 题端到端实跑、视觉盲测与 `kit check` 真实会话验证，并将每次运行的 `RunManifest` 与失败十类归因纳入基线追踪。