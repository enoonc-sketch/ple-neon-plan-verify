# PLE Rev 4.0 §7.4 协议契约测试对照表（P-01 至 P-08）

| 用例编号 | 协议要求 | 注入条件 | 预期结果 | 真实被测函数 / 类（Canonical T17） | 对应测试文件与用例名 |
|---|---|---|---|---|---|
| **P-01** | 正常 `task` 首帧 | `protocol=1` 与合法 `session_id`/`instruction`/`timeout_s` | 正确解析 `TaskContext`，协议版本与会话字段一致 | `ple.protocol.p01_p08_guards.validate_task_frame` | `tests/test_protocol_p01_p08.py::test_p01_valid_initial_task_frame` |
| **P-02** | `protocol != 1` 拒绝 | 首帧注入 `protocol=2` 或 `protocol=0` | 抛出 `ProtocolVersionError`，终止会话且不发非法请求 | `ple.protocol.p01_p08_guards.validate_task_frame` | `tests/test_protocol_p01_p08.py::test_p02_reject_unsupported_protocol_version` |
| **P-03** | 请求结果乱序返回 | 连续注册 `req-1`、`req-2`，先返回 `req-2` 再返回 `req-1` | `InFlightRouter` 严格按 `request_id` 路由，双方 Future 收到各自结果 | `ple.protocol.p01_p08_guards.InFlightRouter` | `tests/test_protocol_p01_p08.py::test_p03_out_of_order_response_routing` |
| **P-04** | `exec` 返回超时 | 注入 `exit_code=124` 或 `timed_out=True` | `check_exec_timeout` 抛出 `ToolTimeoutError`，正常 `exit_code=0` 放行 | `ple.protocol.p01_p08_guards.check_exec_timeout` | `tests/test_protocol_p01_p08.py::test_p04_exec_timeout_retry_then_replan` |
| **P-05** | `read_file` 返回截断 | 分段读取前两页返回 `truncated=True`，末页 `truncated=False` | `read_full_file_guarded` 自动翻页拼接完整内容，绝不把截断页当完整文件 | `ple.protocol.p01_p08_guards.read_full_file_guarded` | `tests/test_protocol_p01_p08.py::test_p05_read_file_truncated_guard` |
| **P-06** | 收到 `cancel` 信号 | 触发 `handle_cancel()` 与 `BudgetManager.mark_cancelled()` | 取消在途 Future、阻止新请求（`CancelledError`）并进入 `must_enter_finalize()` | `ple.protocol.p01_p08_guards.InFlightRouter` + `ple.planner.budget.BudgetManager` | `tests/test_protocol_p01_p08.py::test_p06_cancel_stops_requests_and_emits_concise_done` |
| **P-07** | >16 MiB 帧或畸形 JSON | 注入 16 MiB + 1 B 载荷及含 `NaN` 字典 | 发送前本地抛出 `ProtocolFrameError`，不推给 evaluator | `ple.protocol.p01_p08_guards.encode_guarded_frame` | `tests/test_protocol_p01_p08.py::test_p07_intercept_oversized_and_malformed_frames` |
| **P-08** | 长命令持续运行保活 | 传入长命令 `command_timeout_s` | `websocket_keepalive_kwargs` 返回独立 `ping_interval`/`ping_timeout`/`max_size`，不因 ping timeout 误断 | `ple.protocol.p01_p08_guards.websocket_keepalive_kwargs` | `tests/test_protocol_p01_p08.py::test_p08_long_command_keepalive_and_timeout` |
