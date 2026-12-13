# Rev 4.0 §7.4 协议契约验收对照表（P-01 至 P-08）

| 用例编号 | 场景 | 注入条件 | 预期结果 | 实现模块与入口（T17 v3 Canonical） | 对应测试文件与用例 |
|---|---|---|---|---|---|
| **P-01** | 正常 `task` 首帧 | `{"protocol": 1, "session_id": ..., "instruction": ...}` | 正确初始化 `TaskContext` 与协议版本 `1` | `ple/protocol/p01_p08_guards.py::validate_task_frame` | `tests/test_protocol_p01_p08.py::test_p01_normal_task_first_frame` |
| **P-02** | `protocol != 1` | `{"protocol": 2, ...}` | 抛出 `ProtocolVersionError`，记录不支持的协议版本，拒绝启动会话 | `ple/protocol/p01_p08_guards.py::validate_task_frame` | `tests/test_protocol_p01_p08.py::test_p02_unsupported_protocol_closes_session` |
| **P-03** | 两个请求结果乱序返回 | 依次注册 `req-1`、`req-2`，先收到 `req-2` 结果再收到 `req-1` 结果 | 严格按 `request_id` 路由到对应 `Future`，调用者收到正确结果 | `ple/protocol/p01_p08_guards.py::InFlightRouter` | `tests/test_protocol_p01_p08.py::test_p03_out_of_order_results_routed_by_id` |
| **P-04** | `exec` 超时 | `exit_code=124` 或 `timed_out=True` | 抛出 `ToolTimeoutError`，标记工具超时供上层有限重试或重规划 | `ple/protocol/p01_p08_guards.py::check_exec_timeout` | `tests/test_protocol_p01_p08.py::test_p04_exec_timeout_retry_then_replan` |
| **P-05** | `read_file` 截断 | `truncated=True` | 不把截断内容当完整文件，按 `chunk_lines` 分段循环读取直至 `truncated=False` | `ple/protocol/p01_p08_guards.py::read_full_file_guarded` | `tests/test_protocol_p01_p08.py::test_p05_read_file_truncated_guard` |
| **P-06** | 收到 `cancel` | 调用 `router.handle_cancel()` | 取消在途请求，置 `cancelled=True`，拒绝新注册请求（`CancelledError`） | `ple/protocol/p01_p08_guards.py::InFlightRouter.handle_cancel` | `tests/test_protocol_p01_p08.py::test_p06_cancel_stops_requests_and_sends_done` |
| **P-07** | >16 MiB 帧或畸形 JSON | 超 16 MiB 负载或含 `NaN`/不可序列化对象 | 本地发送前抛出 `ProtocolFrameError`，不把协议错误推给 evaluator | `ple/protocol/p01_p08_guards.py::encode_guarded_frame` | `tests/test_protocol_p01_p08.py::test_p07_oversized_and_malformed_frames_blocked` |
| **P-08** | 长命令持续运行 | `command_timeout_s=1800.0` | 配置长命令解耦的 `ping_interval=20.0`、`ping_timeout` 与 `max_size=16 MiB` | `ple/protocol/p01_p08_guards.py::websocket_keepalive_kwargs` | `tests/test_protocol_p01_p08.py::test_p08_long_command_keepalive_config` |
