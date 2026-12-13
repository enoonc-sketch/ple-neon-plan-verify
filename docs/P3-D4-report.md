# P3-D4 报告：视觉链路确定性核心

## 需求判定

2026-12-12 对 29 题输入做了实测盘点，结论如下。

**视觉需要已证实。** 以下题目存在无文本替代的图像输入：

- `data-hall-device-takeoff`：17 张 PNG 图纸，6800×4400（设备表/平面，无文本替代）。
- `data-hall-mep-routing` 与 `data-hall-mep-routing-offset`：输入只有 7 张 PNG（1600×1100）加代码。
- `cooling-water-flush-plan`：4 份曲线图 PDF 零文本层（TR-0412/0413/0415/0419）。
- `fire-test-validation-memo`、`fire-solve-convergence`、`les-mesh-resolution`：各 1 张剖面 PNG，1600×2000。

视觉有益但非唯一通道：`eor-review-corrections` 有 59 份大图幅图纸 PDF（有文本层、内容空间化）；`landscape-sheet-revision` 为平面图集 PDF。

不依赖视觉：DXF 9 题（文本格式 CAD，可解析）；其余题 PDF 均有文本层（抽查低文本仅 `cooling-water-flush-plan`）。

**现状缺口：** 此前没有任何图片能到达模型；`read_drawing` 对图片只打印 format/size/mode；无能力探测。

**检索判定：需要已证实，但本对话不建（边界）。** PDF 标准库体量大（`foundation-strategy` 3368 页/107.9MB、`mv-conveyance` 2339 页、`division-26` 1571 页、`heat-rejection` 1537 页），现 `lookup_code` grep 原始文件搜不到 PDF 文本、`read_drawing` 只回前 300 行、工具结果 20000 字符截断。检索列 P4。

## 范围

建视觉链路确定性核心 `ple/quality/vision.py`，链路如下：

- `probe_image`：sha256/尺寸探测，原图不改。
- `make_overview`：长边 ≤1600，只作导航。
- `RoiBox`：归一化定位。
- `crop_roi`：原图全分辨率裁剪；enhanced 为轻度对比度 1.15 + 锐化 1.5，无统一阈值/二值化。
- `compare_readings`：双视图字段级 exact match，分 confirmed/disputed/single_view；disputed 与 single_view 不进计算（`usable_values`）。
- `image_content_part`：OpenAI 兼容 data URL。
- `capability_probe_messages`：200×80 数字图探测消息构造，期望回复 "7"。
- `score_readings`：字段级评分；空标注 accuracy=None，不编造。

## 改动文件

- `ple/quality/vision.py`：新建 494 行（Gemini 写，落地修正 1 处 import）。
- `tests/test_p3_d4_vision.py`：新建 278 行、15 个测试（Gemini 登录失效，Edison 本地写，文件头注明）。

未改 agent/tools/prompts。图片进模型消息的接线（工具结果目前纯字符串、`shorten` 假设字符串）列 D6 集成，明确未做。

## 测试

- D4 新增 15 个测试（目标 ≥10，达成）。
- 本地全量：1147 通过、1 跳过、22 subtests。
- ruff：0。
- mypy 双口径：0（293 文件）。
- P3 累计新增 81 个测试（19+34+13+15）。

## 核验方式

- 本地冒烟：6800×4400 生成图，总览 1600×1035、scale 0.235294，全分辨率裁剪 pixel_box 正确，增强 bytes 不同，原图 byte 不变；加全量回归。
- 云测试机 ple-test-1 复核通过（2026-12-12）：2 文件 md5 全 OK，D4 测试 15 通过，全量 1148 通过 0 跳过（本地 1 跳过云端不跳），ruff 0，mypy 双口径 0（293 文件）。
- kit check 未重跑（无协议/taskbridge/submission/serve 改动）。
- `taskbridge.py` SHA 不变，`submission.yaml` 模型仍为 google-cloud/gemini-4-neon。

## 已知事项

- 视觉盲测 NOT RUN：无 30 份人工标注集、本地无 NEON；`score_readings` 已备好评分函数，不承诺准确率。
- 能力探测只构造消息、未发请求：NEON 是否接受 image_url part 未实测。
- agent 接线未做（D6）。
- PDF 曲线图栅格化未接：t04 有 pdftoppm 切片片段未被调用，`vision.py` 只处理图片文件。
- Pillow 非直接依赖：matplotlib 传递依赖 13.0.0，lazy import；缺失时纯逻辑可用、图片函数抛 RuntimeError。
