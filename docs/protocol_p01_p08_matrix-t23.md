# §7.4 协议契约测试对照表（P-01 至 P-08）

对应共享实现：`ple/protocol/p01_p08_guards.py`（T17 v3 原字节定稿）  
对应离线测试：`tests/test_protocol_contract.py`（8 个真实测试，零 Mock 类）

| 用例编号 | 注入条件 / 协议场景 | 预期行为 | 对应实现符号 | 对应测试函数 |
|---|---|---|---|---|
| **P-01** | 正常 `task` 首帧（`protocol=1`、含合法 `session_id` / `instruction`） | 解析并返回 `TaskContext`，锁定协议版本与会话上下文 | `validate_task_frame`, `TaskContext` | `tests/test_protocol_contract.py::test_p01_valid_first_frame` |
| **P-02** | `protocol != 1`（如 `protocol=2`） | 抛出 `ProtocolVersionError`，记录不支持版本并终止会话，零非法请求 | `validate_task_frame`, `ProtocolVersionError` | `tests/test_protocol_contract.py::test_p02_unsupported_protocol` |
| **P-03** | 两个在途请求结果乱序返回（`req-2` 先于 `req-1` 到达） | `InFlightRouter` 严格按 `request_id` 路由至对应 `Future` | `InFlightRouter.register`, `InFlightRouter.resolve` | `tests/test_protocol_contract.py::test_p03_out_of_order_routing` |
| **P-04** | `exec` 返回 `exit_code=124` 或 `timed_out=True` | 抛出 `ToolTimeoutError` 标记工具超时，供有限重试或 DAG 重规划 | `check_exec_timeout`, `ToolTimeoutError` | `tests/test_protocol_contract.py::test_p04_exec_timeout_handling` |
| **P-05** | `read_file` 返回 `truncated=True` | 严禁将截断片段视为完整文件；自动分段读取并拼接完整内容 | `read_full_file_guarded` | `tests/test_protocol_contract.py::test_p05_truncated_read_pagination` |
| **P-06** | 会话运行中收到 `cancel` 帧 | 取消全部在途 `Future` 并置 `cancelled=True`，拒绝后续新请求 | `InFlightRouter.handle_cancel`, `InFlightRouter.register` | `tests/test_protocol_contract.py::test_p06_cancel_graceful_done` |
| **P-07** | 出站帧 `> 16 MiB` 或含畸形 JSON（如 `NaN` / `Inf`） | 发送前在本地抛出 `ProtocolFrameError` 拦截，不向 evaluator 推送协议错误 | `encode_guarded_frame`, `MAX_FRAME_BYTES`, `ProtocolFrameError` | `tests/test_protocol_contract.py::test_p07_oversize_and_malformed_guard` |
| **P-08** | 长命令持续运行（如 1800 s） | `websocket_keepalive_kwargs` 解耦 WS ping 保活与长命令超时，避免误断 | `websocket_keepalive_kwargs` | `tests/test_protocol_contract.py::test_p08_long_command_keepalive` |
