# 任务书 T21：错开结构网格的数据大厅 MEP 路由

| 元数据维度 | 详细设定 |
|---|---|
| **任务编号 / 专业方向** | T21 / 机械工程（非规整错开柱网数据中心复杂空间 MEP 管线优化与水力压损控制） |
| **责任角色** | 首席空间几何优化与流体输运科学家兼资深数据中心 MEP 总工（PE — Complex MEP Routing） |
| **核心学科理论域** | 非规整障碍物拓扑与定向包围盒（OBB / Capsule）斜段精确碰撞几何、45° 偏置绕柱水力局部阻力优化（Darcy-Weisbach & ASHRAE 局部损失）、工厂预制母线槽离散角度约束、$2N$ 物理冗余分隔与错位转换支吊架力学 |
| **算力与时间预算** | 单题上限 6 h / 2 vCPU / 4 GB RAM（推荐分配：错位柱网/防火包覆/转换梁解析 50 min，走廊拓扑分解与斜向绕柱 3D 路由求解 110 min，OBB/胶囊体精准防碰与 Darcy-Weisbach 压损双算 80 min，图表与方案编制 70 min，独立复核 50 min） |
| **核心交付物** | 《错开结构网格数据大厅 MEP 路由优化设计方案》+ 完整 3D 路由与标准角度弯头/变径清册 + 水力/风阻压损对比复核表 + 精确斜段零碰撞与冗余隔离验证报告 |

---

## 一、物理本质、工程背景与决策边界

与 T19 的规整正交柱网数据大厅不同，既有工业建筑改造、异形地块或带大型转换桁架的建筑常出现**错开结构网格（Staggered Structural Grid）**——相邻跨结构柱不在同一直线上，且主次转换梁标高高低错落。当常规模块化的“直线贯通大管廊”直接撞上错位结构柱时，盲目用一连串 $90^\circ$ 急弯硬绕会瞬间引发四大灾难性后果：

1. **斜向偏置几何漏碰与 AABB 误报**：采用 $45^\circ$ 偏置绕柱时，传统轴对齐包围盒（AABB）会把斜管虚胖成巨大方块导致无解误报；反之若只检查直段节点又会漏检斜段管身刮蹭柱角防火包覆层。
2. **局部水力/风阻压损暴涨**：连续四只 $90^\circ$ 急弯叠加变径会使最不利冷冻水环路阻力翻倍，导致末端 CRAH/CDU 流量严重失衡、机柜局部过热；改用双 $45^\circ$ 缓偏置弯头或低长宽比渐缩变径，可将局部阻力削减 50%–65%。
3. **预制设备制造几何刚性约束**：封闭母线槽（Busway）是工厂定尺预制构件，仅存在标准 $90^\circ$ / $45^\circ$ 水平或垂直弯头且每段具备最小节段长度（如 $\ge 300\text{–}500\text{ mm}$）；画成“$23.7^\circ$ 任意斜拉绕柱”在工程上根本无法加工制造！
4. **$2N$ 物理冗余共因失效风险**：为了躲避错位柱，若被迫把 A 路与 B 路母线槽或主/备冷冻水管挤进同一条窄缝并排贴靠，单处漏水或机械撞击就会瞬间瘫痪双路电源，彻底摧毁数据中心容错等级。

---

## 二、权威规范与复杂路由工程标准矩阵

| 标准 / 规范 | 关键章节与条款 | 核心定量约束与水力判据 | 复杂空间实操焦点 |
|---|---|---|---|
| **ASHRAE Fundamentals (Ch. 21 & 22) & SMACNA** | Duct & Pipe Fitting Loss Coefficients | 矩形风管扁平变径长宽比上限 $\le 4:1$（极端不得超 $6:1$）；扩张角 $\le 15^\circ\text{–}30^\circ$、收缩角 $\le 30^\circ\text{–}45^\circ$；$90^\circ$ 弯头内加导流叶片（Turning Vanes）可将局部系数 $C_0$ 从 $1.2$ 降至 $0.25$ | 错位窄缝处风管扁平变径必须核算水力直径 $D_h = \frac{2ab}{a+b}$ 变化带来的等效压损增量 |
| **Uptime Institute Tier III/IV & ASHRAE TC 9.9** | Concurrent Maintainability & Physical Separation | A/B 双路供配电与主备冷水管路须维持规定物理隔离间距（典型 $\ge 1.0\text{–}1.5\text{ m}$ 或隔列布置），杜绝单点共因失效 | 绕柱方案中必须逐段校验 `dist(Path_A, Path_B) >= sep_min` |
| **NEC (NFPA 70) Art. 110.26 & 368** | Dedicated Space & Busway Fittings | 电气盘柜上方绝对禁水；封闭母线槽采用标准预制角度弯头与规范散热/插接净空 | 严禁对刚性母线槽生成非标准任意角度斜段 |
| **ASCE 7 & SMACNA Seismic Restraint** | Trapeze & Offset Bracing | 错位梁位下方的悬空绕柱段须配置结构转换钢梁（Supplemental Steel / Trapeze）生根，并在偏置弯头处增设抗震侧向支撑与热膨胀补偿 | 错开梁网下若无转换吊梁，现场吊杆找不到生根点 |

---

## 三、输入数据解析协议与标准化 Schema

### 1. 强制提取清单
- **非规整结构几何**：全部错位柱精确中心坐标 $(x_i, y_i)$、裸柱截面及**防火包覆/装饰包柱总外包络尺寸**；所有转换主梁、次梁起止坐标及各自梁底标高（BOS）；容许吊挂点与楼板净高。
- **工艺与路由参数**：机柜排布、端头设备接管口坐标、各系统管径/风管尺寸/保温/法兰外包络、设计流量/流速、最大允许总压损预算 $\Delta P_{\max}$、母线槽标准允许角度集合 $\{0^\circ, 45^\circ, 90^\circ\}$ 及最小直段长度、A/B 冗余最小物理分隔距。

### 2. 标准化复杂路由数据结构 Schema（`staggered_mep_t21.json`）

```json
{
  "columns": [{"id": "C-12", "x": 12.5, "y": 8.0, "w_bare_m": 0.50, "d_bare_m": 0.50, "fireproofing_m": 0.050}],
  "beams": [{"id": "B-04", "p1": [0, 8.0], "p2": [30, 8.0], "width_m": 0.40, "bos_m": 4.65}],
  "constraints": {
    "min_clear_z_m": 3.30, "ab_min_sep_m": 1.20,
    "busway_allowed_angles_deg": [45, 90], "busway_min_seg_m": 0.45,
    "duct_max_aspect_ratio": 4.0, "max_water_dp_kpa": 45.0, "max_air_dp_pa": 180.0
  },
  "routes": [
    {"id": "PCW-A-MAIN", "type": "water", "path": "A", "id_m": 0.2027, "r_env_m": 0.195, "flow_m3_s": 0.065, "waypoints_m": []}
  ]
}
```

---

## 四、核心计算几何与水力压损数学模型

### 1. 胶囊体（Capsule）与定向包围盒（OBB）精确三维防碰模型
对每一斜向或正交管段（中心线段 $P_1 P_2$、有效外包络半径 $R_{\text{env}}$）与带防火包覆的结构柱长方体 $B_c = [x_c \pm (w/2+t_{\text{fp}})] \times [y_c \pm (d/2+t_{\text{fp}})] \times [z_{\min}, z_{\max}]$：
- 严格求解**三维线段到轴对齐长方体（Segment-to-AABB）的精确最小欧氏距离** $d(P_1P_2, B_c)$（绝不用斜段外接大盒子近似！），满足：
  $$d(P_1 P_2, B_c) \ge R_{\text{env}} + \delta_{\text{tol}}$$
- 对弯头拐点 $V_k$（转弯半径 $R_{\text{bend}}$，转角 $\theta \in \{45^\circ, 90^\circ\}$），验证圆弧扫掠内/外缘均无柱角侵入，且母线槽每个转角满足离散制造约束：
  $$\theta_k = \arccos\left(\frac{\mathbf{u}_{k-1} \cdot \mathbf{u}_k}{\|\mathbf{u}_{k-1}\|\|\mathbf{u}_k\|}\right) \in \{45^\circ, 90^\circ\} \pm 0.1^\circ, \qquad \|P_{k+1} - P_k\| \ge L_{\text{min,fab}}$$

### 2. Darcy-Weisbach 沿程与局部绕柱压损方程
- **工艺冷冻水管总压损**：
  $$\Delta P_{\text{water}} = \sum_{j} f_j \frac{L_j}{D_{\text{in}}} \frac{\rho v^2}{2} + \sum_{m} K_m \frac{\rho v^2}{2} \le \Delta P_{\text{budget}}$$
  其中摩阻系数 $f$ 由 **Colebrook-White 方程**（或 Haaland 显式高精度近似）依雷诺数 $Re = \frac{\rho v D_{\text{in}}}{\mu}$ 与相对粗糙度 $\epsilon / D_{\text{in}}$ 求解；双 $45^\circ$ 偏置弯头总 $K \approx 2 \times 0.16 = 0.32$，远优于双 $90^\circ$ 急弯总 $K \approx 2 \times 0.45\text{–}0.75 = 0.90\text{–}1.50$！
- **矩形风管变径段压损**（采用 Huebscher 等效圆径 $D_e = 1.30 \frac{(ab)^{0.625}}{(a+b)^{0.25}}$ 与 ASHRAE 局部损失系数 $C$）：
  $$\Delta P_{\text{air}} = \sum_j f_j \frac{L_j}{D_{e,j}} \frac{\rho_a v_j^2}{2} + \sum_m C_m \frac{\rho_a v_m^2}{2} \le \Delta P_{\text{air,budget}}$$

---

## 五、三段式精细执行流程（Plan → Execute → Verify）

### Phase 1：Plan（非规整柱网拓扑分解与分级避让策略）
1. 将全部错位柱（叠加防火包覆厚度）与错落转换梁底标高投影绘制成二维“净空走廊可行图（Clear Corridor Map）”，自动识别出贯穿大厅的最大无柱直通道与柱冲突热点。
2. 制定刚柔并济的分级分配优先级：
   - **第一梯队（锁定最直通道）**：刚性强、定制角度贵、难绕柱的 **A/B 路封闭母线槽**与超大截面主风管；
   - **第二梯队（优先 $45^\circ$ 缓偏置或扁平变径）**：工艺冷冻水主干管与次级风管（用双 $45^\circ$ 偏置绕柱代替 $90^\circ$ 直角绕柱，或风管在 $AR \le 4:1$ 内做缓坡变径穿缝）；
   - **第三梯队（柔性高机动层）**：小口径支管、喷淋支线与弱电光纤槽道；
   - **冗余硬分隔**：把 A 路与 B 路分配至错位柱阵的独立平行通道，确保全程隔离距 $\ge d_{\text{sep,min}}$。

### Phase 2：Execute（路由优化求解、水力双算与可施工性落图）
1. **精确 3D 路由生成**：结合约束最短路径（A* / Visibility Graph 限于 $0^\circ/45^\circ/90^\circ$ 离散方向集）与标高分层，为每条系统生成精确三维节点链 `waypoints_m`。
2. **全量斜段精确防碰验证**：运行 Segment-to-Segment 与 Segment-to-AABB 精确求距引擎，校验硬碰 = 0、软碰 = 0、柱防火包覆零刮蹭、NEC 禁水区零入侵、A/B 冗余隔离 100% 达标。
3. **压损增量与支吊架生根核算**：逐条计算总压损并对比理想直线路由的增量百分比；若单路压损逼近红线，立即局部放大管径一档或为矩形急弯增设导流叶片（Turning Vanes）并重算达标；同时标明错位梁下需增设的转换型钢吊架（Trapeze / Supplemental Steel）位置与荷载估算。

### Phase 3：Verify（独立新对话 + 独立几何与水力双脚本复核）
1. 独立几何校验脚本重读最终坐标文件，逐段复验所有 $45^\circ/90^\circ$ 弯头角度精度、母线槽最小直段长度、斜段到带防火层结构柱最小距离及 A/B 路最小间距。
2. 独立水力脚本复核 Darcy-Weisbach 沿程/局部压损（偏差 $< 0.5\%$）。

---

## 六、Python 科学计算与自动化校核工具链蓝图

```python
# 模块结构：t21_staggered_mep_optimizer.py
# 1. seg_to_aabb_exact_3d(p1, p2, box_min, box_max): 精确求解斜段到带防火包覆柱/梁的最小三维欧氏距离
# 2. verify_fabrication_angles(waypoints, allowed_angles, min_seg): 强制母线槽/大管仅含 45°/90° 标准弯头与最小直段
# 3. calc_hydraulics_dw(waypoints, d_in, flow, rho, mu, rough, k_map): 计算 Colebrook-White 沿程+局部压损与直管对照增量
# 4. verify_2n_separation(routes_a, routes_b, min_sep_m): 穷举 A 路与 B 路所有管段验证物理冗余分隔距离达标
# 5. plot_staggered_corridors(columns, beams, routes, out_png): 导出带防火柱包覆与 45° 绕柱细节的平面/局部放大图
```

---

## 七、不确定性量化、敏感性分析与边界工况矩阵

| 边界工况 / 复杂空间痛点 | 工程风险 | 优化对策 |
|---|---|---|
| **错位柱恰好卡在两排机柜的热通道中心** | 母线槽或冷水管无法直线通过该列 | 优先将主干移至柱旁相邻无柱列，或利用柱两侧双 $45^\circ$ 偏置并提前核实不遮挡机柜顶部垂直出线/烟囱接口 |
| **相邻跨转换梁底标高相差 $0.6\text{ m}$** | 原本直走的管道撞上深转换梁腹板 | 切忌私自宣称“在主转换梁腹板开大洞”；采用局部压低至深梁底绕行（同步在冷水高点加自动排气阀），或风管扁平变径贴梁底穿过 |
| **冷水管多处 $45^\circ$ 绕柱引起热膨胀推力偏移** | 管道从常温 $20^\circ\text{C}$ 降至冷冻水 $7^\circ\text{C}$ 发生收缩应力集中 | 利用 $45^\circ$ 偏置臂本身作为自然热补偿（Natural Offset Flexibility），并在适当直段设固定支架（Anchor）与导向支架（Guide） |
| **两根并行大管同时绕柱时发生内外圈干涉** | 外圈管道转弯半径大于内圈，易在拐角挤碰 | 并行绕柱采用**同心等距偏置（Concentric Offset）**，外圈拐点沿轴线提前 $\Delta s = \Delta w \tan(\theta/2)$ 启动转弯 |

---

## 八、资深科学家与总工深度避坑清单

| 陷阱现象 | 几何 / 流体根因 | 典型后果 / 误差量级 | 自动化拦截断言 |
|---|---|---|---|
| **1. 用 AABB 检斜段导致误报或漏检刮柱角** | 轴对齐包围盒无法表达 $45^\circ$ 倾斜圆柱体 | 虚假碰撞无解，或真撞柱角未报 | 强制使用精确 `seg_to_aabb_exact_3d` 与胶囊体求距 |
| **2. 为封闭母线槽生成非标任意角度（如 $27^\circ$）** | 工厂预制母线槽仅支持标准 $45^\circ/90^\circ$ 弯头 | 现场无法制造安装，彻底作废 | `verify_fabrication_angles()` 对所有母线槽段强制断言 |
| **3. 忘记结构柱防火包覆/建筑装饰包柱厚度** | 按裸钢柱尺寸紧贴绕过，施工加 50–75 mm 防火板顶死 | 现场大规模返工拆改 | 结构柱包围盒强制按 `bare + 2 * fireproofing` 建模 |
| **4. 绕柱弯头翻倍却不验算水力/风阻压损** | 连续急弯导致最不利环路压损超出泵/风机扬程 | 末端冷量不足引发服务器高温宕机 | `assert dp_total <= dp_budget` 且优先以 $45^\circ$ 替代 $90^\circ$ |
| **5. 绕柱被迫把 A/B 冗余路径贴在一起走** | 破坏 $2N$ 容错物理隔离原则 | 降级 Tier 认证或审图否决 | `assert min_dist(Path_A, Path_B) >= ab_min_sep_m` |
| **6. 忽略错位梁网下的支吊架生根位置** | 管道偏置到无梁纯楼板薄弱区，现场无处挂大管 | 施工延误与附加钢结构变更 | 在方案中显式标注偏置段转换型钢吊架（Trapeze）坐标与跨度 |

---

## 九、交付物标准结构模板与签发级规范

1. **Section 1 — Executive Optimization Summary**：错开柱网挑战概述、零碰撞认证、压损控制达标率及 A/B 冗余隔离验证结论。
2. **Section 2 — Staggered Grid Topology & Corridor Allocation Strategy**：柱网错位坐标与防火包覆清单、净空走廊划分、刚性/柔性专业优先级分配逻辑。
3. **Section 3 — Complete 3D Routing & Standard Fittings Schedule**：逐系统三维节点坐标、标准 $45^\circ/90^\circ$ 弯头清单、风管变径尺寸/长宽比及最小制造节段校验表。
4. **Section 4 — Hydraulic & Airflow Pressure Drop Verification**：`| 系统ID | 理想直管压损 | 绕柱方案沿程压损 | 局部弯头/变径压损 | 总压损 | 增量(%) | 预算上限 | 状态 |`
5. **Section 5 — Exact Clash Audit, 2N Separation & Constructability**：精确斜段/柱角最小净距 Top 10 表、A/B 路最小隔离距验证、转换支吊架生根详述及平面/局部绕柱放大图。

---

## 十、定量验收门禁与一票否决检查表

- **精确斜段几何与制造约束**
  - [ ] **[一票否决]** 独立精确胶囊体/线段求距脚本确认：全部直段与 $45^\circ$ 斜段硬碰撞 = 0、软碰撞 = 0、柱防火包覆零侵占、NEC 禁水违规 = 0。
  - [ ] **[一票否决]** 全部母线槽与刚性大管均采用标准可预制弯头角度（$45^\circ/90^\circ$）且满足最小节段长度。
- **水力压损与冗余安全**
  - [ ] **[一票否决]** 经双算验证，绕柱后的全部水/风干管总压损 $\le$ 设计扬程/全压预算，且 A/B 路冗余最小物理隔离距 100% 达标。
  - [ ] 已明确给出错位梁下转换吊架生根与冷水管热膨胀/排气配置方案。
