# Rev 4.0 §7.4 协议合同验收对照表（P-01 至 P-08）

| 用例编号 | 场景名称 | 注入条件 | 预期结果 | 对应真实模块函数 | 对应测试文件 |
|---|---|---|---|---|---|
| P-01 | 正常 task 首帧 | 收到 `protocol=1`、`session_id`、`instruction` 与 `timeout_s` | 成功构建 `TaskContext`，协议版本与会话字段正确 | `ple.protocol.p01_p08_guards.validate_task_frame` | `tests/test_protocol_p01_p08.py::test_p01_valid_task_init_frame` |
| P-02 | 不支持的协议版本 | 首帧 `protocol != 1`（如 `protocol=2`） | 抛出 `ProtocolVersionError`，结束会话，不发非法请求 | `validate_task_frame` / `ProtocolVersionError` | `tests/test_protocol_p01_p08.py::test_p02_unsupported_protocol_version` |
| P-03 | 两个请求结果乱序返回 | 依次登记 `req-1`、`req-2`，先收到 `req-2` 结果再收到 `req-1` 结果 | 按 `request_id` 精确路由，双方调用者收到各自对应结果 | `InFlightRouter.register` / `InFlightRouter.resolve` | `tests/test_protocol_p01_p08.py::test_p03_out_of_order_request_routing` |
| P-04 | `exec` 超时判定 | `exec` 返回 `exit_code=124` 或 `timed_out=True` | 抛出 `ToolTimeoutError`，标记工具超时，供上层有限重试或重规划 | `check_exec_timeout` / `ToolTimeoutError` | `tests/test_protocol_p01_p08.py::test_p04_exec_timeout_retry_and_replan` |
| P-05 | `read_file` 截断拦截 | `read_file` 返回 `truncated=True` 与部分内容 | 不把截断内容当完整文件，自动按页分段续读直至 `truncated=False` | `read_full_file_guarded` | `tests/test_protocol_p01_p08.py::test_p05_read_file_truncated_guard` |
| P-06 | 收到 `cancel` 信号 | 运行中调用 `handle_cancel()` | 取消在途请求并禁止注册新请求（抛出 `asyncio.CancelledError`） | `InFlightRouter.handle_cancel` / `register` | `tests/test_protocol_p01_p08.py::test_p06_cancel_stops_requests_and_emits_done` |
| P-07 | 超大帧（>16 MiB）或畸形 JSON | 发送 >16 MiB 负载或含 `NaN`/不可序列化对象 | 发送前本地拦截抛出 `ProtocolFrameError`，不推送给 evaluator | `encode_guarded_frame` / `ProtocolFrameError` | `tests/test_protocol_p01_p08.py::test_p07_oversize_and_malformed_json_blocked` |
| P-08 | 长命令保活与超时收尾 | 长命令持续运行，需要独立 WebSocket keepalive 参数 | `ping_interval=20s`、`ping_timeout` 与长命令解耦，`max_size=16 MiB` | `websocket_keepalive_kwargs` | `tests/test_protocol_p01_p08.py::test_p08_long_command_keepalive_and_timeout` |
