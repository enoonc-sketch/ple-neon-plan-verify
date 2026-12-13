# 任务书 T23：LES 火灾算例网格尺寸依据

| 元数据维度 | 详细设定 |
|---|---|
| **任务编号 / 专业方向** | T23 / 机械工程（大涡模拟 LES 火灾动力学空间分辨率论证、ASME V&V 20 网格收敛指数 GCI 与算力权衡） |
| **责任角色** | 首席湍流大涡模拟（LES）与火灾动力学科学家兼资深消防工程师（FPE） |
| **核心学科理论域** | 浮力火羽流特征尺度 $D^*$ 相似律、大涡模拟滤波尺度与亚格子湍动能占比（Pope / MTR 准则）、顶棚射流边界层厚度与开口几何解析度、Richardson 外推与 ASME V&V 20 网格收敛指数（GCI）、FFT 泊松加速质因数与 $\Delta x^{-4}$ 算力标度律 |
| **算力与时间预算** | 单题上限 6 h / 2 vCPU / 4 GB RAM（推荐分配：火源曲线/建筑几何/对照数据解析 45 min，多阶段 $D^*/\Delta x$、几何尺度、GCI 与算力全量双算 100 min，分区网格架构优化与图表绘制 85 min，论证报告撰写 75 min，独立复核 55 min） |
| **核心交付物** | 《LES 火灾算例网格尺寸选型与网格无关性论证报告》+ 全工况四维分辨率校验矩阵 + GCI 收敛性分析表/曲线 + 推荐分区网格配置（含 FFT 质因数与内存/耗时预算） |

---

## 一、物理本质、工程背景与决策边界

在大涡模拟（Large Eddy Simulation, LES——如 NIST FDS 核心范式）中，空间网格尺寸 $\Delta x$ 不仅仅决定数值离散截断误差，更直接充当**隐式低通空间滤波器（Implicit Spatial Filter）**：尺度大于 $\Delta x$ 的含能大涡由 Navier-Stokes 方程直接解析，尺度小于 $\Delta x$ 的小涡则交由亚格子模型（Smagorinsky / Deardorff SGS）近似。

网格选型面临典型的**物理精度 vs 算力四次方爆炸（$\Delta x^{-4}$ Scaling Law）**刚性矛盾：
- 网格过粗：火羽流空气卷吸率（Entrainment）严重失真、薄层顶棚射流（Ceiling Jet）被数值抹平、探测器/喷头响应时间偏慢、狭小门洞/排烟口流速剖面崩溃；
- 网格过细：三维网格数按 $\Delta x^{-3}$ 暴增，显式 CFL 时间步长同步按 $\Delta x^{-1}$ 缩短，单次网格尺寸减半意味着计算量激增 **16 倍**、内存激增 **8 倍**，直接突破工程工期与 4 GB 硬件边界。

**核心科学论证目标**：绝不能仅凭单一峰值火源的 $D^*/\Delta x$ 交差！必须构建**“火羽流特征尺度 × 火源物理尺度 × 建筑开口/顶棚射流几何尺度 × GCI/MTR 网格无关性验证 × 硬件算力约束”五位一体论证体系**，给出经得起核管会/权威审图 FPE 拷问的最优主网格与 $2:1$ 局部嵌套加密方案。

---

## 二、权威规范与 LES 分辨率判据矩阵

| 标准 / 权威指南 | 关键章节与条款 | 核心无量纲定量判据 | 审图高频质询要点 |
|---|---|---|---|
| **NUREG-1824 / NUREG-1934** | Fire Model V&V — Plume Resolution | 特征火源直径分辨率 $D^*/\Delta x \in [4, 16]$：其中 $4$ 为粗网格最低底线、$10$ 为工程常规推荐标准、$16$ 为精细研究级 | 若同时关注早期探测/喷头启动（小 $\dot{Q}$）与后期排烟（大 $\dot{Q}$），必须分别校核两个阶段的 $D^*/\Delta x$！ |
| **NIST FDS User's Guide** | Section on Mesh Resolution & Multi-Mesh | 建议狭小门窗、排烟口、补风口短边至少跨越 **4–6 个网格**；顶棚射流厚度（$\approx 0.05H\text{–}0.10H$）内宜有 $\ge 3\text{–}5$ 层网格；网格纵横比 $AR \le 2$（火源核心区力争 $1:1:1$）；相邻嵌套网格分辨率比严格限定 $1:1$ 或 $1:2$；每维网格数应可分解为 $2^a 3^b 5^c$ | 大质数维数（如 127 或 131）会使 FDS 泊松 FFT 求解器退化慢数倍 |
| **ASME V&V 20-2009** | Standard for Verification and Validation in CFD | 基于三套系统加密网格（细 $h_1$ / 中 $h_2$ / 粗 $h_3$，加密比 $r = h_2/h_1 \ge 1.3$）的 Richardson 外推与网格收敛指数 $\text{GCI}_{\text{fine}}^{21}$ | 确认关键工程指标（ASET、顶棚温度、能见度）处于渐近收敛区且离散误差满足容限 |
| **Pope (2000) / FDS MTR 准则** | LES Turbulence Resolution | 湍流解析度指标 $\text{MTR} = \frac{k_{\text{sgs}}}{k_{\text{res}} + k_{\text{sgs}}} \le 0.20$（即直接解析至少 80% 以上总湍动能） | 若提供流场湍动能统计输出，MTR 是证明真正实现 LES（而非伪 RANS）的黄金理论依据 |

---

## 三、输入数据解析协议与标准化 Schema

### 1. 强制提取清单
- **火灾热释放曲线 $\dot{Q}(t)$**：精准提取全部特征时刻的 $\dot{Q}$（kW）——① 感烟/感温探测器或喷头预期动作时的**早期临界小火 $\dot{Q}_{\text{det}}$**；② 增长中期代表值；③ 稳态设计**峰值火源 $\dot{Q}_{\text{peak}}$**；以及火源物理尺寸 $L_f \times W_f$（等效直径 $D_f = \sqrt{4A_f/\pi}$）。
- **环境与几何特征尺度**：环境温度 $T_\infty$（K）、空气密度 $\rho_\infty$（$\text{kg/m}^3$，注意高海拔地区气压修正！）、比热容 $c_p$（$\text{kJ/(kg}\cdot\text{K)}$）；房间总尺寸 $L \times W \times H$、最小门洞/排烟口/补风口短边尺寸 $b_{\text{vent}}$、机柜/货架通道净宽 $b_{\text{aisle}}$、关键监测高度（喷头距顶棚、人员眼高 $1.8\text{–}2.0\text{ m}$）。
- **多网格对照数据（如输入包提供）**：粗/中/细三套候选网格的单元尺寸 $h_3 > h_2 > h_1$、对应关键输出指标值（$\phi_3, \phi_2, \phi_1$，如最高温度、热通量、烟层高度、ASET）及实测运行耗时/内存。

### 2. 标准化网格论证数据结构 Schema（`les_mesh_t23.json`）

```json
{
  "ambient": {"rho_kg_m3": 1.204, "cp_kj_kg_k": 1.005, "t_inf_k": 293.15, "g_m_s2": 9.81},
  "fires": [
    {"stage": "Detection_Actuation", "q_kw": 350.0, "area_m2": 0.50},
    {"stage": "Design_Peak", "q_kw": 2500.0, "area_m2": 2.25}
  ],
  "geometry": {
    "domain_m": [24.0, 16.0, 6.0], "ceiling_h_m": 6.0,
    "critical_openings": [{"name": "Exhaust Vent", "min_dim_m": 0.60}, {"name": "Doorway", "min_dim_m": 0.90}, {"name": "Aisle", "min_dim_m": 1.20}]
  },
  "candidate_dx_m": [0.40, 0.25, 0.20, 0.15, 0.10, 0.05],
  "gci_data": {"h": [0.10, 0.20, 0.40], "aset_s": [312.0, 318.5, 342.0], "t_peak_c": [485.0, 476.0, 440.0]}
}
```

---

## 四、核心数学物理模型与控制方程体系

### 1. 浮力特征火源直径 $D^*$（强制 SI 单位配套！）
$$D^* = \left( \frac{\dot{Q}}{\rho_\infty \, c_p \, T_\infty \, \sqrt{g}} \right)^{2/5}$$
> **量纲铁律**：若 $\dot{Q}$ 以 **kW**（$\text{kJ/s}$）代入，$c_p$ 必须以 **$\text{kJ/(kg}\cdot\text{K)}$**（$\approx 1.005$）代入；若 $\dot{Q}$ 以 **W** 代入，$c_p$ 必须以 **$\text{J/(kg}\cdot\text{K)}$**（$\approx 1005$）代入！
> 验证基准算例：$\dot{Q} = 1000\text{ kW}$ 标准海平面空气下，$D^* = \left(\frac{1000}{1.204 \times 1.005 \times 293.15 \times \sqrt{9.81}}\right)^{0.4} \approx 0.961\text{ m}$（可作为单元测试常量永久锁死防单位错乱！）。

### 2. 四维空间几何分辨率硬判据
对候选网格尺寸 $\Delta x$ 同步计算：
1. 浮力羽流分辨率：$R_{\text{plume}} = D^* / \Delta x$（目标：峰值火 $10\text{–}16$，早期探测火 $\ge 4\text{–}6$）；
2. 火源几何覆盖度：$R_{\text{fire}} = D_f / \Delta x$（目标：$\ge 4\text{–}6$，确保火源表面非单格点源）；
3. 最小开口/排烟口解析度：$R_{\text{open}} = b_{\text{vent,min}} / \Delta x$（目标：$\ge 4\text{–}6$ 格）；
4. 顶棚射流厚度解析度：依 Alpert 经验关系，顶棚射流厚度 $\delta_{\text{cj}} \approx 0.05 H\text{–}0.10 H$，要求 $\delta_{\text{cj}} / \Delta z \ge 3\text{–}5$ 层。

### 3. ASME V&V 20 网格收敛指数（GCI）与 Richardson 外推方程
设有三套系统加密网格 $h_1 < h_2 < h_3$，加密比 $r_{21} = h_2 / h_1,\ r_{32} = h_3 / h_2$，对应关键工程输出 $\phi_1, \phi_2, \phi_3$，差值 $\varepsilon_{32} = \phi_3 - \phi_2,\ \varepsilon_{21} = \phi_2 - \phi_1$：
- 收敛形态判定：$R_c = \varepsilon_{21} / \varepsilon_{32}$：若 $0 < R_c < 1$ 为单调收敛（Monotonic Convergence）；若 $-1 < R_c < 0$ 为振荡收敛；若 $|R_c| \ge 1$ 为发散！
- 表观收敛阶 $p$（隐式不动点迭代求解；等比 $r_{21}=r_{32}=r$ 时显式化为 $p = \frac{\ln|\varepsilon_{32}/\varepsilon_{21}|}{\ln r}$）：
  $$p = \frac{1}{\ln(r_{21})}\left|\ln\left|\frac{\varepsilon_{32}}{\varepsilon_{21}}\right| + q(p)\right|, \qquad q(p) = \ln\left(\frac{r_{21}^p - s}{r_{32}^p - s}\right), \quad s = \text{sign}(\varepsilon_{32}/\varepsilon_{21})$$
- 相对误差与细/中网格收敛指数（安全系数 $F_s = 1.25$ 用于三套及以上网格，$F_s = 3.0$ 用于仅两套网格）：
  $$e_a^{21} = \left|\frac{\phi_1 - \phi_2}{\phi_1}\right|, \qquad \text{GCI}_{\text{fine}}^{21} = \frac{F_s \, e_a^{21}}{r_{21}^p - 1}, \qquad \text{GCI}_{\text{med}}^{32} = \frac{F_s \, e_a^{32}}{r_{32}^p - 1}$$
- 渐近收敛区间检验：$\frac{\text{GCI}^{32}}{r_{21}^p \, \text{GCI}^{21}} \approx 1.0$。

### 4. FDS FFT 友好质因数分解与算力标度律
每维网格数 $N \in \{2^a 3^b 5^c \mid a,b,c \in \mathbb{Z}_{\ge 0}\}$；三维局部嵌套网格总单元数与内存估算：
$$N_{\text{total}} = \sum_{m} N_{x,m} N_{y,m} N_{z,m}, \qquad \text{RAM}_{\text{est}} \approx 1.3 \cdot (N_{\text{total}} / 10^6)\ \text{GB}$$

---

## 五、三段式精细执行流程（Plan → Execute → Verify）

### Phase 1：Plan（多目标物理尺度梳理）
1. 明确该 LES 算例的最终工程决策目标（例如：评估人员疏散 ASET、评估喷头动作时间、评估钢梁热暴露或机械排烟效率）——不同工程目标对应的主导控制尺度完全不同！
2. 收集全部火源阶段 $\dot{Q}$、关键开口尺寸、顶棚高度与已有敏感性数据，建立候选网格扫描表。

### Phase 2：Execute（四维分辨率计算、GCI 分析与分区网格架构设计）
1. **全候选网格四维量化扫描**：用 Python 对从 $0.05\text{ m}$ 到 $0.50\text{ m}$ 的全部候选 $\Delta x$ 计算：早期与峰值 $D^*/\Delta x$、$D_f/\Delta x$、最小开口跨越格数、顶棚射流层数、全域均布网格数、内存占用及相对计算耗时倍数（以基准网格为 $1\times$）。
2. **网格无关性与 GCI 定量论证**：若题目提供多套网格仿真结果，按 ASME V&V 20 完整求解收敛阶 $p$、Richardson 外推真值 $\phi_{\text{ext}}^{21}$、$\text{GCI}^{21}$、$\text{GCI}^{32}$ 与渐近比；若无现成多网格数据，明确制定建议的**三步网格敏感性验证计划**（粗/中/细三套比值 $r \approx 1.5\text{–}2.0$ 的预演方案与判停标准 $<5\%$）。
3. **最优分区嵌套网格设计（Multi-Mesh Optimization）**：
   - 在火源近场与主羽流核心区采用精细各向同性网格（如 $\Delta x_{\text{fine}} = 0.10\text{ m}$，满足 $D^*/\Delta x \in [10, 16]$ 及窄口 $\ge 5$ 格）；
   - 在远场烟气输运区采用严格 **$2:1$ 对齐**的较粗网格（如 $\Delta x_{\text{coarse}} = 0.20\text{ m}$），大幅削减总单元数 60%–75% 而不牺牲羽流核心精度；
   - 精确给出每一个 `&MESH` 块的 `XB`、`IJK`、质因数分解证明（全为 $2^a 3^b 5^c$）、接口对齐校验与 2 核/4 GB 算力合规性证明。

### Phase 3：Verify（独立新对话 + 双脚本复核）
1. 独立脚本验证 $D^*$ 单元测试（$1000\text{ kW} \to 0.961\text{ m}$），复算所有阶段的 $D^*/\Delta x$、GCI 数值、网格对齐整除性、质因数分解与总内存（误差 $< 0.05\%$）。
2. 核实选定网格坐标与火源/风口/门洞边界完美贴合（无半格错位强制吸附导致的风口面积畸变！）。

---

## 六、Python 科学计算与自动化校核工具链蓝图

```python
# 模块结构：t23_les_mesh_justification.py
# 1. calc_d_star(q_kw, rho=1.204, cp_kj=1.005, t_inf=293.15, g=9.81):
#    内嵌自检 assert abs(calc_d_star(1000.0) - 0.9612) < 0.002 防 kW/W 单位失误
# 2. evaluate_candidate_grids(dx_list, fires, geom): 输出四维分辨率矩阵、总单元数、RAM 与相对耗时 (dx^-4)
# 3. compute_asme_gci(h1, h2, h3, phi1, phi2, phi3): 迭代求表观阶 p、外推值 phi_ext、GCI21/GCI32 与渐近比
# 4. nearest_fft_friendly_int(n): 搜索最近且仅含质因数 {2, 3, 5} 的最优网格数并校验 1:2 接口整数对齐
# 5. verify_opening_snapping(mesh_xb, dx, openings): 检查风口/门洞边界是否恰好落在网格节点上（零面积畸变）
```

---

## 七、不确定性量化、敏感性分析与边界工况矩阵

| 边界工况 / 论证挑战 | 物理失真风险 | 科学对策 |
|---|---|---|
| **极低功率阴燃火或早期探测火（$\dot{Q} = 50\text{–}150\text{ kW}$）** | $D^*$ 仅 $0.30\text{–}0.45\text{ m}$，若按 $D^*/\Delta x = 10$ 算需 $3\text{–}4\text{ cm}$ 网格，大空间根本算不动 | 明确采用**火源近场局部嵌套加密**（仅覆盖火源及羽流上升柱体），远场用 $2:1$ 过渡，并结合经验模型（Alpert / DETACT）交叉校验早期探测器响应 |
| **高海拔低气压城市（如丹佛 1600 m，$\rho_\infty \approx 1.00\text{ kg/m}^3$）** | 直接套海平面 $\rho_\infty = 1.204$ 会使 $D^*$ 偏差 ~8% | 严格按题目场地海拔与环境温度用理想气体状态方程 $\rho_\infty = P/(R T_\infty)$ 重算真实密度 |
| **粗/中/细三套网格出现振荡收敛（$R_c < 0$）或表观阶异常（$p > 3$）** | 常见于大涡模拟瞬态湍流随机波动未做充分时间平均 | 先对瞬态输出曲线做合理时窗滑动平均（或积分总量如 ASET / 累计热剂量）再算 GCI，并在报告中客观披露湍流统计不确定度 |
| **风口/障碍物尺寸不是 $\Delta x$ 的整数倍** | FDS 会将风口强行吸附（Snap）至最近网格面，导致 0.50 m 宽排烟口在 0.20 m 网格下被拉伸成 0.60 m（面积暴增 20%！） | 强制校核所有关键风口/门洞尺寸与 $\Delta x$ 的整除性，优先选公因子网格尺寸，若不可避免须计算吸附前后面积误差并做流速补偿 |

---

## 八、资深科学家与总工深度避坑清单

| 陷阱现象 | 物理 / 数值根因 | 典型定量误差量级 | 自动化拦截断言 |
|---|---|---|---|
| **1. $\dot{Q}$ 用 W 而 $c_p$ 用 $\text{kJ/(kg}\cdot\text{K)}$ 算 $D^*$** | 分子分母差 1000 倍，导致 $D^*$ 放大 $1000^{0.4} = 15.85$ 倍 | 整份网格尺寸选型彻底荒谬作废 | 内置基准单元测试 `assert abs(D*(1000kW) - 0.961) < 0.002` |
| **2. 只按峰值火源算 $D^*/\Delta x$，漏掉早期小火** | 探测/喷头动作期火源远小于峰值 | 早期 $D^*/\Delta x$ 跌破 3，探测时间错判 **30%–100%** | 强制输入多阶段火源列表，同时输出早期与峰值分辨率 |
| **3. 忽略狭小排烟口/顶棚射流几何尺度** | 高功率火源 $D^*$ 很大，单看 $D^*/\Delta x=10$ 选出的粗网格跨不过窄排烟口 | 排烟口面积因网格吸附畸变 **20%–50%** | 强制校验 `opening_min_dim / dx >= 4` 且检查吸附面积误差 |
| **4. 选定大质数维数（如 127, 137）或非整数对齐接口** | 破坏 FDS 泊松 FFT 加速并诱发多网格交界面压力发散 | 计算速度暴跌 **3–10 倍**或求解崩盘 | `assert max_prime_factor(N) <= 5` 且接口严格 $1:1$ 或 $1:2$ |
| **5. 仅用两套网格却误用 $F_s = 1.25$ 算 GCI** | ASME V&V 20 规定仅两套网格必须采用保守安全系数 $F_s = 3.0$ | 离散不确定度低估 **2.4 倍** | 按可用网格套数自动切换 `Fs = 1.25 if n_grids >= 3 else 3.0` |
| **6. 忽略 $\Delta x^{-4}$ 算力预算，推荐超出硬件极限的细网格** | 理论纸上谈兵，实际 4 GB 内存瞬间 OOM | 方案不可执行 | 强制附带总单元数、RAM（$\le 3\text{ GB}$）与计算量标度表 |

---

## 九、交付物标准结构模板与签发级规范

1. **Section 1 — Executive Mesh Recommendation**：最终推荐主网格与局部加密尺寸、核心指标速览（$D^*/\Delta x$、最小开口格数、GCI、总单元数与预估内存）。
2. **Section 2 — Multi-Scale Physical Resolution Analysis**：多阶段火源 $D^*$ 计算过程、四维分辨率候选网格扫描总表（`| $\Delta x$(m) | 早期$D^*/\Delta x$ | 峰值$D^*/\Delta x$ | 排烟口格数 | 顶棚射流层数 | 吸附误差% | 总单元数 | 内存(GB) | 相对耗时 |`）。
3. **Section 3 — Grid Independence & ASME V&V 20 GCI Assessment**：三套网格对比表、表观收敛阶 $p$、Richardson 外推值、$\text{GCI}^{21}$ 与渐近比检验（附关键指标随网格加密收敛曲线图）。
4. **Section 4 — Recommended Multi-Mesh Architecture & Computational Feasibility**：分区网格 `XB` / `IJK` 精确配置表、FFT 质因数分解校验、$1:2$ 接口对齐图及算力合规论证。
5. **Section 5 — Limitations & Peer-Review Sign-Off**：亚格子不确定度说明及审图结论。

---

## 十、定量验收门禁与一票否决检查表

- **无量纲尺度与单位纪律**
  - [ ] **[一票否决]** $D^*$ 计算单位严格匹配（通过 $1000\text{ kW} \to 0.961\text{ m}$ 基准断言），且同时覆盖早期关键火源与设计峰值火源。
  - [ ] **[一票否决]** 四维尺度（$D^*$、火源物理尺寸、最小开口/排烟口跨格与吸附误差、顶棚射流层数）全部量化校验。
- **GCI 与工程可执行性**
  - [ ] 若提供多套网格对照数据，已完成 ASME V&V 20 GCI 全套双算核验（$F_s$ 系数准确）；否则给出了完整三套网格灵敏度验证方案。
  - [ ] 推荐分区网格满足 $1:1/1:2$ 严格对齐、纵横比 $\le 2$、每维最大质因数 $\le 5$ 且内存严格符合硬件上限。
