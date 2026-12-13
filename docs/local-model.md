# PLE 本地免费模型接法指南（Local Model Setup）

本文档说明在本地开发与单任务试跑阶段，如何接入免费模型进行调试与验证，同时保持提交目标配置不变。

## 1. 原则与边界

1. **提交目标固定不变**：`submission.yaml` 中的 `model_api: google-cloud/gemini-4-neon` 已锁定，**严禁修改**。
2. **本地不跑 NEON**：NEON 仅作为 Kaggle 线上评测提交目标。本地阶段：
   - 不运行 NEON；
   - 不创建 GCP 项目；
   - 不开通计费（Billing）；
   - 不启用 Vertex AI。
3. **密钥零入库**：API 密钥只能放在环境变量或未纳入版本控制的本地环境文件（`local.env`）中，**代码中严禁出现任何密钥字面量或硬编码凭证**。

## 2. 推荐本地免费模型配置（复用 2026-12-09 已验证的 `local.env` 机制）

2026-12-09 单任务试跑已验证通过 `local.env` + OpenAI 兼容网关方式接入免费模型。

在仓库根目录（或运行目录）创建 `local.env`（确保已在 `.gitignore` 中忽略）：

```bash
# 本地免费模型名称（2026-12-09 已验证）
MODEL_NAME=gemini/gemini-3.5-flash-lite

# OpenAI 兼容接口地址与密钥（由 evaluator / kit 或本地环境变量注入）
OPENAI_BASE_URL=https://your-local-or-free-openai-compatible-endpoint/v1
OPENAI_API_KEY=your_api_key_here

# 可选模型运行参数（均有安全默认值）
MAX_OUTPUT_TOKENS=32000
MODEL_TIMEOUT_S=120
MODEL_MAX_RETRIES=4
REASONING_EFFORT=medium
```

加载环境变量后运行（evaluator / `kit` 设置 `OPENAI_BASE_URL` 与 `OPENAI_API_KEY` 的方式保持不变）：

```bash
set -a
source local.env
set +a
```

## 3. 配置项与启动校验说明

`ple/config.py` 在启动和构建客户端时会进行集中校验：

| 环境变量 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `MODEL_NAME` | 调用模型时必填 | 无（缺失不再报裸 `KeyError`） | 本地推荐 `gemini/gemini-3.5-flash-lite` |
| `OPENAI_BASE_URL` | 视网关而定 | 空（使用 SDK 默认值） | evaluator / kit 或本地代理注入 |
| `OPENAI_API_KEY` | 调用模型时必填 | 空 | 仅通过环境变量传入，绝不写入日志或源码 |
| `MAX_OUTPUT_TOKENS` | 否 | `32000` | 正整数，上限 `1000000` |
| `MODEL_TIMEOUT_S` | 否 | `120.0` | 单次模型请求超时（秒），须 `> 0` |
| `MODEL_MAX_RETRIES` | 否 | `4` | 可重试错误的最大重试次数，须 `>= 0` |
| `REASONING_EFFORT` | 否 | `""` | 可选：`low` / `medium` / `high` / `none` / 空 |

若缺少 `MODEL_NAME` 或参数格式非法，`ple/config.py` 会在启动日志中明确指出缺失/错误的变量名，并抛出 `ModelConfigError`，避免导入阶段直接抛出难以定位的裸 `KeyError`。

## 4. 验证方式

- **单元测试（无网络、不调真实模型）**：运行 `pytest tests/test_p2_d4_model_session_evidence.py`，验证配置解析、缺变量报错、重试判定与上下文截断。
- **真实连通性（仅主机执行）**：在已加载 `local.env` 的主机环境执行 `kit check`（`model` 与 `listen` 阶段）。对话沙箱内不执行真实模型连通测试。
