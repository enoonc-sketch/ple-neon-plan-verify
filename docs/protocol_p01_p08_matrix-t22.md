# PLE Rev 4.0 §7.4 协议合同验收对照表（P-01 至 P-08）

| 用例编号 | 协议场景 | 注入条件 | 预期结果 | 对应实现模块（T17 v3 canonical） | 对应测试文件与函数 |
|---|---|---|---|---|---|
| **P-01** | 正常 task 首帧 | 发送 `protocol=1`、有效 `session_id` / `instruction` / `timeout_s` | 返回 `TaskContext`，`protocol=1`，`cancelled=False` | `ple/protocol/p01_p08_guards.py` (`validate_task_frame`) | `tests/test_protocol_contract.py::test_p01_valid_task_frame` |
| **P-02** | 非法协议版本 | 发送 `protocol=2`（`!= 1`） | 抛出 `ProtocolVersionError`，拒绝进入会话 | `ple/protocol/p01_p08_guards.py` (`validate_task_frame`) | `tests/test_protocol_contract.py::test_p02_unsupported_protocol_version` |
| **P-03** | 响应乱序返回 | 注册 `req-1`、`req-2`，先 `resolve(req-2)` 再 `resolve(req-1)` | `InFlightRouter` 按 `request_id` 精确路由，调用者收到正确响应 | `ple/protocol/p01_p08_guards.py` (`InFlightRouter`) | `tests/test_protocol_contract.py::test_p03_out_of_order_request_routing` |
| **P-04** | `exec` 超时处理 | 注入 `exit_code=124` 或 `timed_out=True` | `check_exec_timeout` 抛出 `ToolTimeoutError` 触发有限重试或重规划 | `ple/protocol/p01_p08_guards.py` (`check_exec_timeout`) | `tests/test_protocol_contract.py::test_p04_exec_timeout_detected` |
| **P-05** | `read_file` 截断 | 首页返回 `truncated=True`，次页返回 `truncated=False` | `read_full_file_guarded` 不把截断内容当完整文件，自动分页拼接 | `ple/protocol/p01_p08_guards.py` (`read_full_file_guarded`) | `tests/test_protocol_contract.py::test_p05_read_file_truncated_paginates_to_completion` |
| **P-06** | 收到 `cancel` | 在途请求挂起时调用 `router.handle_cancel()` 并尝试新注册 | 取消在途 future，置 `cancelled=True`，拒绝新注册请求 | `ple/protocol/p01_p08_guards.py` (`InFlightRouter.handle_cancel`) | `tests/test_protocol_contract.py::test_p06_cancel_stops_new_requests_and_cancels_inflight` |
| **P-07** | 超大帧 / 畸形 JSON | 发送含 `NaN` 负载或 `>16 MiB` 负载 | `encode_guarded_frame` 本地发送前抛出 `ProtocolFrameError` 拦截 | `ple/protocol/p01_p08_guards.py` (`encode_guarded_frame`) | `tests/test_protocol_contract.py::test_p07_oversized_and_malformed_frames_blocked_locally` |
| **P-08** | 长命令保活 | 调用 `websocket_keepalive_kwargs(command_timeout_s=1800.0)` | 返回 `ping_interval=20.0`、`ping_timeout=180.0`、`max_size=16 MiB` | `ple/protocol/p01_p08_guards.py` (`websocket_keepalive_kwargs`) | `tests/test_protocol_contract.py::test_p08_long_command_keepalive_kwargs` |
