# P3-D1 交付报告

- **日期**：2026-12-12
- **交付范围**：P3-D1（台账来源规范化、高风险门禁、来源冲突裁决、证据链校验、计算输入证据门禁扩展）
- **基线参照**：P2 收口基线（1065 通过、1 跳过）；`taskbridge.py` 未动，`submission.yaml` 未动（提交模型仍为 `google-cloud/gemini-4-neon`）

---

## 1. 范围

| 编号 | 模块 / 能力项 | 实现内容 | 状态 | 证据路径 |
|---|---|---|---|---|
| 1 | `audit_sourced_parameters` | 在 `ledger.py` 末尾新增 `audit_sourced_parameters(ledger)`，统计 `provenance` 属于 `SOURCED_PROVENANCES` 的参数总数、具备有效 `evidence_id` 的数量、缺失证据数量及按字母序排列的缺失参数名列表；审计函数已实现且 3 个用例通过（未对历史任务基线 ledger 执行批量统计，无基线审计数实测值） | DONE | `ple/engineering/ledger.py`、`tests/test_p3_d1_ledger.py`（第一步 3 个用例） |
| 2 | 5 类来源 + `model_candidate` 门禁 | 将 `PROVENANCE` 更新为 5 类标准来源（`document`、`measured`、`derived`、`assumption`、`model_candidate`）；新增 `PROVENANCE_ALIASES`（`source`→`document`、`computed`→`derived`）与 `normalize_provenance`（同时保留 `ACCEPTED_PROVENANCE` 中历史值向后兼容）；`new_parameter` 支持归一化及可选字段 `confirmed_by`；`validate_ledger` 对进入计算的 `model_candidate` 增加 `E_MODEL_CANDIDATE_IN_CALC` 硬门禁（需合法 `confirmed_by` 例外） | DONE | `ple/engineering/ledger.py`、`tests/test_p3_d1_ledger.py`（第二步 4 个用例） |
| 3 | `source_conflict` | 新建来源冲突处理模块 `resolve_source_conflict(candidates, high_risk=False)`，先对候选来源归一化，按 `version` → `authority` → `updated_at` 顺序裁决；无法区分时返回 `unresolved` 并保留全部候选（不取平均、不按出现次数裁决）；`high_risk=True` 且存在 2 个及以上不同值时直接返回 `unresolved` 并在 `decision` 写明“高风险参数不得自动取平均” | DONE | `ple/quality/source_conflict.py`、`tests/test_p3_d1_ledger.py`（第三步 4 个用例） |
| 4 | 证据链检查 | 在 `validate_ledger` 中新增 `register` 行引用检查：对带 `evidence_ids` 的行，引用不存在时报错 `E_EVIDENCE_REF_MISSING`（`location="register[<下标>]"`）；对带 `calc_ids` 的行，引用不存在时报已有错误码 `E_CALC_MISSING`（`location="register[<下标>]"`）；保留 `parameters` 原有的 `E_EVIDENCE_MISSING` 检查，不重复报错、不串码 | DONE | `ple/engineering/ledger.py`、`tests/test_p3_d1_ledger.py`（第四步 4 个用例） |
| 5 | G-2（计算输入证据门禁扩展） | 将 `validate_ledger` 中 `E_CALC_UNSUPPORTED_PARAM` 从原先仅检查 `model` / `solver` 扩展至全部 `SOURCED_PROVENANCES` 参数（含 `document`、`measured`、`model_candidate` 及兼容旧值）；被计算引用且缺少有效 `evidence_ids` 时报 `error` 级 `E_CALC_UNSUPPORTED_PARAM`；保留 `model_candidate` 携带合法 `confirmed_by` 时的豁免规则 | DONE | `ple/engineering/ledger.py`、`tests/test_p3_d1_ledger.py`（第五步 4 个用例） |

---

## 2. 改动的文件与行数

| 文件路径 | 变更类型 | 行数变化 / 说明 | 状态 |
|---|---|---|---|
| `ple/engineering/ledger.py` | 修改 | 由 827 行变为 994 行（核验阶段 3 项格式/规范修复，均不改逻辑，见 §5 第 3 条） | DONE |
| `ple/quality/source_conflict.py` | 新增 | 225 行 | DONE |
| `tests/test_p3_d1_ledger.py` | 新增 | 604 行（19 个 pytest 用例） | DONE |
| `tests/test_kitcheck_official_frame.py` | 修改 | 仅删除 1 行无用注释 | DONE |
| `taskbridge.py`、`submission.yaml` | 未动 | 提交模型仍为 `google-cloud/gemini-4-neon` | DONE |

---

## 3. 测试

### 3.1 新增用例清单（`tests/test_p3_d1_ledger.py`，共 19 个）

- **第一步：sourced 参数证据审计（3 个）**
  1. `test_audit_sourced_parameters_all_with_evidence`
  2. `test_audit_sourced_parameters_none_with_evidence`
  3. `test_audit_sourced_parameters_mixed`
- **第二步：5 类来源归一化与 `model_candidate` 硬门禁（4 个）**
  4. `test_normalize_provenance_aliases_canonical_and_unknown`
  5. `test_model_candidate_in_calc_rejected_without_valid_confirmation`
  6. `test_model_candidate_in_calc_allowed_with_valid_confirmation`
  7. `test_legacy_source_parameter_still_validates`
- **第三步：来源冲突裁决与高风险保护（4 个）**
  8. `test_resolve_source_conflict_newer_version_wins`
  9. `test_resolve_source_conflict_higher_authority_wins`
  10. `test_resolve_source_conflict_unresolved_preserves_all_candidates`
  11. `test_resolve_source_conflict_high_risk_multi_value_unresolved`
- **第四步：register 证据链检查（4 个）**
  12. `test_register_missing_evidence_ref_reports_error`
  13. `test_register_valid_evidence_and_calc_refs_pass`
  14. `test_register_missing_calc_ref_reports_e_calc_missing`
  15. `test_parameter_missing_evidence_still_reports_e_evidence_missing`
- **第五步：G-2 计算输入证据门禁扩展（4 个）**
  16. `test_calc_document_param_without_evidence_reports_unsupported`
  17. `test_calc_measured_param_with_evidence_passes`
  18. `test_calc_model_candidate_with_valid_confirmed_by_exempt_from_unsupported`
  19. `test_calc_legacy_solver_param_without_evidence_still_reports_unsupported`

### 3.2 测试与静态检查实测结果

| 检查项 | 实测结果 | 状态 | 证据路径 / 依据 |
|---|---|---|---|
| 新用例 pytest（本地） | 19/19 通过 | DONE | `tests/test_p3_d1_ledger.py` |
| 新用例 pytest（云电脑 `ple-test-1`） | 19/19 通过 | DONE | `tests/test_p3_d1_ledger.py` |
| 全量回归 pytest（云电脑 `ple-test-1`） | 1085 通过、0 失败、0 跳过（基线 1065 + 19 个新用例 + 原先跳过的 1 个在云电脑上改为通过） | DONE | 全量 `tests/`（云电脑 `ple-test-1` 实测） |
| 全量回归 pytest（本地） | 1084 通过、1 跳过 | DONE | 全量 `tests/`（本地实测） |
| `ruff`（自有配置） | 0 | DONE | 仓库自有 `ruff` 配置实测 |
| `mypy`（自有配置） | 0（共 286 个文件） | DONE | 仓库自有 `mypy` 配置实测 |
| `mypy`（默认口径 `--explicit-package-bases --ignore-missing-imports`） | 0（共 286 个文件） | DONE | `mypy --explicit-package-bases --ignore-missing-imports` 实测 |

---

## 4. 核验方式

采用 **本地 + 云电脑 `ple-test-1` 双跑** 核验，逐项状态如下：

| 核验项 | 运行环境 | 状态 | 说明与证据 |
|---|---|---|---|
| D1 新用例集（19 个） | 本地 + 云电脑 `ple-test-1` | DONE | 双环境均 19/19 通过（`tests/test_p3_d1_ledger.py`） |
| 全量测试回归 | 云电脑 `ple-test-1` | DONE | 1085 通过、0 失败、0 跳过；相对 P2 收口基线（1065 通过、1 跳过）新增 19 个新用例通过，且原先跳过的 1 个用例在云电脑环境转为通过 |
| 全量测试回归 | 本地 | DONE | 1084 通过、1 跳过 |
| 代码规范与类型检查（`ruff` / `mypy`） | 仓库自有配置与默认口径 | DONE | `ruff` 自有配置 0；`mypy` 自有配置 0、`--explicit-package-bases --ignore-missing-imports` 口径 0（共 286 个文件） |
| `kit check`（协议与 serve 核验） | `ple-test-1` Docker | NOT RUN | 本次未重跑；D1 仅改 `ple/engineering/ledger.py`、`ple/quality/source_conflict.py` 及测试，未动协议、`taskbridge.py`、`submission.yaml` 与 serve；上次全过记录为 2026-12-11 22:13（第六次） |
| 真模型端到端任务评测（`google-cloud/gemini-4-neon`） | 真机 / 真模型评估环境 | NOT RUN | 本次未运行；`submission.yaml` 未动，提交模型仍为 `google-cloud/gemini-4-neon` |
| 既有任务基线 ledger 的 `audit_sourced_parameters` 批量扫描 | 真任务工作区 | NOT RUN | 本次未运行批量基线台账扫描，无实测审计数；仅通过 3 个单元测试验证审计函数行为 |

---

## 5. 已知事项

1. **`mypy` 纯默认口径（空配置）既有告警**：在完全不带项目配置与参数的纯默认口径（空配置）下，仓库另有 43 条既有问题（来源于 `taskbridge` 等未动文件及第三方库缺失 stub），不属于本次改动引入，不进门禁。
2. **`model_candidate` 双报错属预期设计**：当参数来源为 `model_candidate`、被计算引用、且同时缺少合法 `confirmed_by` 与有效 `evidence_ids` 时，`validate_ledger` 会同时报告 `E_MODEL_CANDIDATE_IN_CALC` 与 `E_CALC_UNSUPPORTED_PARAM`；两条检查分别对应“模型候选未确认禁入计算”与“sourced 参数缺少证据背书”，设计如此，不是 bug。
3. **核验阶段格式/规范修复（均不改逻辑）**：`ple/quality/source_conflict.py` 的 3 处 `zip()` 加 `strict=False`（ruff B905）；`ple/engineering/ledger.py` 的 2 处超长行重排（ruff E501，992→994 行）；`tests/test_kitcheck_official_frame.py` 删 1 行无用注释（mypy unused `type: ignore`）。
4. **来源向后兼容边界**：新代码统一使用 5 类来源（`document`、`measured`、`derived`、`assumption`、`model_candidate`）；旧别名 `source`/`computed` 分别归一化为 `document`/`derived`，其余历史值（`drawing`、`standard`、`solver`、`model`、`mcp`、`sourced`、`guess`、`constant`）保留在 `ACCEPTED_PROVENANCE` 中作向后兼容。`E_MODEL_CANDIDATE_IN_CALC` 仅作用于归一化后为 `model_candidate` 的参数，历史 `model` 值走原有证据规则（在 G-2 扩展后同样受 `E_CALC_UNSUPPORTED_PARAM` 约束）。
