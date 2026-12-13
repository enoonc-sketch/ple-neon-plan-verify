# P3-D6 报告：交付验证、上下文与成本、集成收口（P3 最后一站）

## 范围

按 P3 任务书 D6 做七件事，并认领 D5 三项接线遗留：

- §16 交付验证：新建 `ple/quality/deliverable_check.py`，按文件类型深验证（DOCX 结构/章节、PDF 头/页数/文本、XLSX 双模式打开——公式无缓存值逐格点名判 `PARTIAL`、DXF 段/实体/图层/`$INSUNITS`、IFC STEP 头/`IFCPROJECT`、DWG 头版本判 `PARTIAL`、CSV 列一致性、JSON 期望字段、YAML 保守子集检查判 `PARTIAL`；无 PyYAML/pypdf 不新增依赖，诚实降级）；`RequirementTraceRow`（`PARTIAL` 须带 limitation，否则抛错）+ `trace_finalize_gate` 放行门（强制 FAIL/NOT_VERIFIABLE 拦截、终稿夸大拦截）；`verify_email_state`（只有 `tool_call_ok` 无持久化证据判 `NOT_VERIFIABLE`，工具调用成功不等于持久化成功）；四段式 `build_final_message_v2`。
- 三项 D1 遗留清理：`solve_wiring.build_work_dag_from_plan` 补真实 `verify_anchor` 节点（`phase="VERIFY"`，depends_on 全部 WORK 节点，对应 FSM VERIFY 阶段），`_on_repair` 改走 canonical `WorkDAG.inject_repair`（不再 add_node 绕过），`_on_execute` 跳过 `VERIFY` 节点保执行序列不变；`until()`/`time_for()` 改 BudgetManager 驱动（签名与无期限语义不变，config 预算比例 0.10/0.65/0.17/0.08 未动）；legacy 单对话路径在模型 VERIFIER 循环前接入 `IndependentVerifier`（日志 `verification (legacy): ...`，发现写入 summary 的 Limitations）。
- §17.3 上下文工程：新建 `ple/quality/context_guard.py`（工具目录按 WorkItem 类别/关键词过滤、`bash` 始终保留防死锁；工具返回注入扫描——密钥外泄/指令覆盖/外网执行三类祈使式注入 flag 并加不可信头，规范文本不误报；`TaskState` 台账引用；隐藏任务不进长期缓存的 cache 策略）。
- §19 RunManifest + 指标 + §20.4 失败分类：新建 `ple/quality/run_manifest.py`（只存哈希/路径/计数/枚举，传 `task_text` 等原文 kwarg 直接抛错；`RunMetrics` 六类指标；十类 `FailureCategory`——TASK_PARSE/WORKSPACE/TOOL_SELECT/TOOL_EXEC/ENGINEERING_DATA/CALCULATION/VISION_READ/DELIVERABLE/TIME_RESOURCE/RULES_COMPLIANCE，run 失败必须归类）。
- D5 遗留接线三项全认领：`decide_multipath` 判定日志接进 `solve.py` 仲裁段（仅记录，`required=False` 跳过仲裁是 P4 行为变更，明确未做）；`calc_runner` 旧容差路径改接 `tolerance.py` 四要素（无效规格记 mismatch 不崩溃）；vision 图片进模型消息接线（`tools.read_drawing` 命中图片返回 `[text_part, image_part]`、Pillow 缺失降级文本；`agent.shorten` 容忍 list content、时间提示 list 时 append text part）。
- 8 个代表任务配置锁定（只锁定不跑）：T02/T09/T10/T14/T19/T24/T26/T27，四学科各 2、checks-judge 3 道全含、rubric T02、REGISTERED 5 道、高风险/视觉 4 道；checks 型具体题号待官方清单核对，不编。
- P3 总报告 `docs/P3-report.md`：NEON 起草、Edison 核对填实（六站完成度、8 题锁定表、三道 dry-run 纸面推演、实现级 Gate 与 §22 Gate 分清、P4 入口条件）。

## 改动文件

代码由 NEON 写（T 定，续 D5 分工）：经 Gemini 网页版 enoonc Pro 账号选 4 Neon，规格 + 16 份源文件/摘录分两批附件喂入，NEON 逐批确认行数并提 3 处澄清（verify_anchor 与 `_on_execute` 交互、vision.make_overview 签名、list content 时间提示），Edison 答复后分两批逐文件输出，Edison 审查、落盘、全量核验。10 个交付物：

- `ple/quality/deliverable_check.py`：新建，落盘 935 行。
- `ple/quality/run_manifest.py`：新建，落盘 424 行。
- `ple/quality/context_guard.py`：新建，落盘 219 行。
- `ple/engineering/calc_runner.py`：全文替换，343 行（diff 确认只动容差接线，其余逐字保留）。
- `ple/solve_wiring.py`：全文替换，349 行（diff 确认只加 verify_anchor、跳过 VERIFY、inject_repair 三处）。
- `ple/tools.py`：全文替换，266 行（本地 ruff 排序修复后 267 行；diff 确认图片接线与不可信标记，其余逐字保留）。
- `ple/agent.py`：全文替换，261 行（diff 确认只改 shorten 与时间提示两处）。
- `ple/solve.py`：三个带锚点补丁块共 96 行，Edison 按锚点手工落盘（1735 → 1770 行，diff 确认只动三处，`arbitration: N pair(s)` 日志与 `solver-` 排除一字未改）。
- `tests/test_p3_d6_delivery_context.py`：新建 567 行（本地 mypy 注解修复后 568 行）、18 个测试。
- `docs/P3-report.md`：NEON 草稿 108 行，Edison 填实数字后 112 行。

过程记录（如实）：NEON 自报行数多次不准（如 deliverable_check 自报 584 行、实际 935 行；测试自报 413 行、实际 567 行），判定一律以落盘文件实跑为准；中途 NEON 误拒一次（「超出了我的能力范围」），换措辞重发即恢复正常输出；浏览器转录不可信、只认 Download code 原文件——run_manifest 的转录文本曾与原文件不符（分类枚举与签名都不同），以原文件为准落盘。

本地小修（格式/类型注解层，语义未动）：ruff import 排序 1 处（`ple/tools.py`）；mypy 注解 16 处（`deliverable_check.py` 3 处：`_values_match` 返回 `bool(...)`、删两处未用 type-ignore；`ple/tools.py` 8 处参数/返回/变量注解；测试文件 5 处变量注解与删未用 type-ignore）。

## 测试

- D6 新增 18 个测试（目标 ≥10、规格清单 ≥18，达成），18/18 通过。
- 本地全量：1182 passed、1 skipped、22 subtests passed（D5 基线 1164 通过 + 1 跳过，一个未掉，+18 与新增一致；2 条 warning 为既有 openpyxl sheet 标题超长提示，非 D6 引入）。
- ruff（`ruff check ple tests`，自有配置）：0（All checks passed）。
- mypy 双口径（自有配置 / `--explicit-package-bases --ignore-missing-imports`）：均 0，299 source files（D5 时 295，+3 个新模块与新测试 4 文件）。
- P3 累计新增 116 个测试（19+34+13+15+17+18），超过任务书目标（新增 ≥60、总 ≥1112）。

## 核验方式

- 本地冒烟（逐文件落盘时）：XLSX 公式无缓存判 `PARTIAL` 并点名 `Sheet!A2`；email 只有 `tool_call_ok` 判 `NOT_VERIFIABLE`；终稿夸大（all checks passed）被 trace gate 拦截；manifest 传 `task_text` 直接抛错、十类 FailureCategory 齐全、失败自动归类；注入指令被 flag、规范文本（password 字段说明）不误报；calc_runner `_within_tol` 新旧判定一致。
- 全文替换文件逐个 diff：未改部分逐字保留（calc_runner/solve_wiring/tools/agent）；solve.py 三补丁锚点与变量作用域（`coverage_mapper` 外层定义、legacy 分支可引用；`ledger=None` 时 verifier 内部已处理）逐项核对后落盘。
- `taskbridge.py` SHA-256 不变（`2f15766091ff1be44d58128d690177c7756c75e06650a46f706533e6b31b12a6`），`submission.yaml` 模型仍为 google-cloud/gemini-4-neon，config 预算比例未动，无新增依赖。
- kit check 未重跑（无协议/taskbridge/submission/serve 改动）。
- 云端 ple-test-1 复核（2026-12-12）：整包 md5 吻合，新测试 18/18，全量 **1183 passed, 0 skipped, 22 subtests**，ruff 0，mypy 双口径均 0（299 文件）。首轮云端 1 个失败为打包中文文件名编码损坏（task_books 读不出），已用 Python zipfile 重打整包后复核全过；本地 1 skipped 为 root 下 chmod 用例，云端非 root 正常跑过。

## 已知事项

- `decide_multipath` 只记录判定日志、不跳过仲裁；按需跳过是行为变更，列 P4 评估后开启。
- checks 型 12 题具体题号未核对：8 个代表任务中 T14/T19/T24/T27 评分类型待官方清单核对，正式锁定进 P4 前须逐题确认，当前不记为已确认。
- 视觉盲测 NOT RUN（无标注集）；8 个代表任务端到端实跑 NOT RUN（P4）；§22 真实 MCP 写 NOT RUN（无真实 MCP 服务器/网关）；kit check 真实会话 NOT RUN。
- T19 路径约 2.4 倍最优未动（P4/P6）；独立检索模块未建（D4 已证需要，列 P4，现仍靠 `lookup_code` grep）。
- YAML/PDF/DWG 深验证受无 PyYAML/pypdf 限制诚实判 `PARTIAL`，不假装全验。
- NEON 自报行数多次不准、一次误拒、浏览器转录与原文件不符，见改动文件过程记录；代码内容以落盘实跑通过为准。

## 云测试机复核

云端 ple-test-1 复核（2026-12-12）：整包 md5 吻合，新测试 18/18，全量 **1183 passed, 0 skipped, 22 subtests**，ruff 0，mypy 双口径均 0（299 文件）。首轮云端 1 个失败为打包中文文件名编码损坏（task_books 读不出），已用 Python zipfile 重打整包后复核全过；本地 1 skipped 为 root 下 chmod 用例，云端非 root 正常跑过。 关键文件 md5：deliverable_check 9bfccbc203da28a54e4b6f45c09948e8、run_manifest 06c2d7c022a26726183d3b0f763da22f、测试 cfd9d29d1220fa6b7067d273f56e324c，均吻合。整包 ple-harness-P3-D6.zip 385 条目（重打后 md5 见交付记录）。
