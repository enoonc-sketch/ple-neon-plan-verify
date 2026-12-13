# P3-D5 报告：Critic 五维清单、多路径触发与仲裁语义重设计

## 范围

按 P3 任务书 D5（Rev 4.0 §15；闭合 D2 G-2）做四件事：

- Critic 五维清单：`CRITIC_DIMENSIONS` 五维（任务完整性、参数与读图、规范与边界、计算逻辑、交付质量），每维检查项 + 通过证据；43 个 distinct flag 逐个归维（6/6/14/11/6），52 个样本全归维（缺陷 6/6/14/12/6 合计 44、clean 8 个逐个归维），`sample_dimension_coverage` / `dimension_for_flag` / `dimension_for_sample` / `inspect_by_dimension`。
- 多路径触发：新模块 `ple/quality/multipath.py`，`decide_multipath` 按风险级别 + 计算影响 + 标志位决定（关键数值/安全判断/图纸歧义/高风险结论必开，低风险文档整理不开），可测试函数、非法输入抛 ValueError。
- 伪独立拦截：`validate_path_b` 拒仅换 Prompt/改变量名/改单位显示的第二路径（异构复核才接受）；`decide_path_c` 只在 A/B 实质分歧且预算允许时启用，majority/model vote 直接禁掉。
- 仲裁语义重设计（G-2）：`arbitrate_calculations` 只比较同一量（同名 + 上下文逐键比对 context/task_id/scenario + 量纲核对）；无共享量或上下文冲突判 `not_comparable` 且不卡 finalize gate；同名量纲冲突（kip vs psf）仍判 `disagree`、`layer="unit_context"`；分歧按输入/证据 → 单位/语境 → 公式/方法 → 未解决四层定位，输出 `unresolved` / `affected_deliverables` / `forbidden_parameters`。低层 `compare_values` / `arbitrate` 一字未改（AST 源码段与原版逐字比对一致），新语义全在 `arbitrate_calculations` / `finalize_gate` 层；solve.py 未改，`solver-` 排除规则与 `arbitration: N pair(s)` 日志天然保住。

## 改动文件

代码由 NEON 写（T 定）：经 Gemini 网页版 enoonc Pro 账号选 4 Neon，规格 + 源文件附件喂入，NEON 先确认 8 份材料行数/样本数并提 3 处澄清，Edison 答复后逐文件输出，Edison 审查、转录落盘、全量核验。critic.py 只转录 NEON 的追加段接在原文件末尾（原 292 行 md5 核对未动）。

- `ple/quality/multipath.py`：新建，落盘 250 行（NEON 自报 234 行，差异为空行计数口径，内容逐字转录）。
- `ple/quality/critic.py`：原 292 行 + 追加段 235 行（NEON 自报 234 行）+ 2 空行 = 529 行。
- `ple/quality/arbitration.py`：NEON 全文替换，落盘 449 行（NEON 自报 413 行，差异同上）。
- `tests/test_p3_d5_critic_arbitration.py`：新建 428 行、17 个测试。

行数与 NEON 自报的差异如实记录如上；判定以落盘文件实跑为准，不以自报为准。

## 测试

- D5 新增 17 个测试（目标 ≥12，达成），17/17 通过。
- 本地全量：1164 通过、1 跳过、22 subtests（基线 1147 通过 + 1 跳过，一个未掉，+17 与新增一致）。
- ruff 自有配置：0（All checks passed）。
- mypy 双口径（自有配置 / `--explicit-package-bases --ignore-missing-imports`）：均 0，295 文件（D4 时 293，+multipath 与新测试 2 文件）。
- P3 累计新增 98 个测试（19+34+13+15+17）。

## 核验方式

- 本地冒烟：无关 worker 计算判 `not_comparable` 且 finalize gate 放行（G-2 闭合）；kip vs psf 同名量纲冲突判 `disagree`、`layer="unit_context"`；`sample_dimension_coverage()` 实测五维 defect 6/6/14/12/6=44、clean=8、distinct flags 6/6/14/11/6=43，`FLAG_DIMENSIONS` 43 项。
- 低层函数核对：`compare_values`、`arbitrate`（及 `_is_number`/`_rel_diff`/`_calc_output_values`/`_tolerances`）AST 源码段与原版逐字一致；只有 `arbitrate_calculations` 与 `finalize_gate` 改动，符合设计。
- `taskbridge.py` SHA-256 不变（`2f15766091ff1be44d58128d690177c7756c75e06650a46f706533e6b31b12a6`），`submission.yaml` 模型仍为 google-cloud/gemini-4-neon。
- kit check 未重跑（无协议/taskbridge/submission/serve 改动）。
- 云测试机 ple-test-1 复核：待主 agent 派浏览器执行（本地核验先行，云端数字回来后补记）。

## 已知事项

- multipath 触发/伪独立/Path C 目前是可测试的判定函数，尚未接进 solve.py 的 live 路径（接线列 D6 集成，明确未做）。
- 仲裁分歧定位依赖 calc 记录里已有的 inputs/method/equations_or_reference/standard 等字段；字段缺失时落 `unresolved` 层升级 Path C/人工终审，不以多数票锁定。
- NEON 自报行数与落盘行数有差异（见改动文件），已如实记录；代码内容以落盘实跑通过为准。
- 遗留不变：calc_runner 旧容差路径未改接 tolerance.py（D6 统一）；T19 路径约 2.4 倍最优未动（P4/P6）；§22 真实 MCP 写未做；视觉盲测 NOT RUN、图片进模型接线列 D6。
