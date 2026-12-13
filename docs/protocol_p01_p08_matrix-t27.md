# Rev 4.0 §7.4 协议契约验收用例对照表（P-01 至 P-08）

对应共享协议守卫模块：`ple/protocol/p01_p08_guards.py`
对应协议契约测试文件：`tests/test_protocol_contract.py`

| 用例 | 注入条件 | 预期结果 | 对应测试函数 |
|---|---|---|---|
| **P-01** | 合法 `task` 首帧（`protocol=1`、有效 `session_id` 与 `instruction`） | `validate_task_frame` 返回 `TaskContext`，协议版本为 `1`、会话上下文正确初始化 | `tests/test_protocol_contract.py::TestProtocolContract::test_p01_valid_task_frame` |
| **P-02** | 首帧 `protocol != 1`（如 `2` 或 `0`） | `validate_task_frame` 抛出 `ProtocolVersionError`，记录不支持的协议版本并结束会话，不发非法请求 | `tests/test_protocol_contract.py::TestProtocolContract::test_p02_unsupported_protocol_version` |
| **P-03** | 并发注册 `req_1` 与 `req_2`，评估器乱序先回 `req_2` 再回 `req_1` | `InFlightRouter` 严格按 `request_id` 路由，调用方各自收到匹配结果 | `tests/test_protocol_contract.py::TestProtocolContract::test_p03_out_of_order_request_routing` |
| **P-04** | `exec` 返回 `exit_code=124` 或 `timed_out=True` | `check_exec_timeout` 抛出 `ToolTimeoutError`，标记工具超时以触发有限重试或重规划 | `tests/test_protocol_contract.py::TestProtocolContract::test_p04_exec_timeout_handling` |
| **P-05** | `read_file` 返回 `truncated=True` | `read_full_file_guarded` 拒绝把截断内容当完整文件，自动按行号分段续读直至 `truncated=False` | `tests/test_protocol_contract.py::TestProtocolContract::test_p05_read_file_truncated_guard` |
| **P-06** | 运行中收到 `cancel` | `InFlightRouter.handle_cancel` 取消在途请求并禁止注册新请求（抛 `asyncio.CancelledError`），在收尾窗口内结束会话 | `tests/test_protocol_contract.py::TestProtocolContract::test_p06_cancel_graceful_done` |
| **P-07** | 待发送帧 $> 16\text{ MiB}$ 或含 `NaN`/不可序列化畸形 JSON | `encode_guarded_frame` 在本地发送前拦截并抛出 `ProtocolFrameError`，不把协议错误推给 evaluator | `tests/test_protocol_contract.py::TestProtocolContract::test_p07_oversized_frame_and_bad_json` |
| **P-08** | 长命令持续运行超过 ping 周期 | `websocket_keepalive_kwargs` 将 `ping_interval` / `ping_timeout` 与长命令超时解耦，防止 WebSocket 因 ping timeout 误断 | `tests/test_protocol_contract.py::TestProtocolContract::test_p08_long_command_keepalive` |
