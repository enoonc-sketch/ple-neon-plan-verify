# 任务书 T12：数据中心场地设计，做成 IFC 模型

| 元数据维度 | 详细设定 |
|---|---|
| **任务编号 / 专业方向** | T12 / 土木工程（超大规模数据中心场地总图规划、竖向排水与 OpenBIM / ISO 16739 IFC 建模） |
| **责任角色** | 首席土木系统架构科学家兼资深注册土木/BIM 工程师（PE — Site Civil & OpenBIM） |
| **核心学科理论域** | 城市规划分区指标几何优化、消防车辆转弯包络动力学、场地三维数字地形与竖向排水防洪（Stormwater Detention）、ISO 16739 IFC4/4.3 本体 Schema 与程序化三维几何编译 |
| **算力与时间预算** | 单题上限 6 h / 2 vCPU / 4 GB RAM（推荐分配：用地红线/地形/规划指标解析 50 min，2.5D 总图布局与竖向排水双算 90 min，`ifcopenshell` 程序化 IFC 编译与属性注入 100 min，Schema 校验与边界盒逆向审计 70 min，报告编制 50 min） |
| **核心交付物** | 通过严格校验的《数据中心场地设计 OpenBIM 模型（`.ifc`）》+《场地总图经济技术指标、消防/排水计算与 IFC 架构报告》+ 多视角正交/三维校验渲染图 |

---

## 一、物理本质、工程背景与决策边界

本任务是典型的“**硬核土木工程设计 × 工业级 OpenBIM 数据工程**”双栖难题。仅仅写脚本拼出一个能打开的 `.ifc` 空壳模型，却在工程上违反退红线、消防环道转弯半径或雨水倒灌机房，拿不到高分；反之，工程设计严谨却因 IFC 坐标系原点溢出、单位头错位或空间聚合关系断裂导致校验器报错，同样会直接失分。

从场地物理系统与数据建模双重本质看，必须同时打通四大核心闭环：
1. **规划与安全空间几何闭合**：在宗地红线内扣除法定前/侧/后退距（Setbacks）与地役权/生态缓冲带后，建立数据大厅主楼、柴发院（Generator Yard）、变电站/开关站、冷却设备区、装卸月台、安保门禁及员工停车场的紧凑布局，同时严守最大建筑覆盖率、最大不透水率与停车位配建标准。
2. **重型消防与设备运输机动包络**：数据中心需要 360° 消防环道（典型净宽 $\ge 6.1\text{ m}$ / $20\text{ ft}$，登高面 $\ge 7.9\text{ m}$ / $26\text{ ft}$）及重型变压器/柴发拖车转弯通道，转弯内外半径必须严密验算无建筑/路缘侵占。
3. **重力排水与防洪竖向势场（Gravity-Driven Elevation Field）**：主楼室内地坪标高（FFE）必须高于 100 年一遇洪水位加安全超高，建筑四周散水强制向外找坡（$\ge 2\%$ 严禁倒坡），全部不透水场地径流经由纵横坡与雨水口汇入低洼处的雨水滞蓄池（Detention Pond），且核算挖填土方平衡。
4. **语义精确的 OpenBIM Schema 树**：严格遵循 ISO 16739 空间层级（`IfcProject → IfcSite → IfcBuilding / IfcFacility → IfcBuildingStorey / IfcSpace`），所有几何体具备合法唯一 GUID、规范实体类型、完整 `Pset_*` 工程属性集与精确三维定位矩阵。

---

## 二、权威规范矩阵、版本差异与强制优先级

| 标准 / 规范 | 关键章节与条款 | 核心定量限值与 Schema 要求 | 常见版本/实施差异 |
|---|---|---|---|
| **ISO 16739-1 (IFC4 / IFC4.3 ADD2)** | Spatial Structure, Geometry & Property Sets | 空间树完整闭合；`IfcUnitAssignment` 显式声明米/毫米；`IfcGeometricRepresentationContext`（3D Model）配置正确；土木/场地实体优先用 IFC4.3 `IfcFacility`/`IfcRoad`/`IfcPavement` 或 IFC4 `IfcGeographicElement`/`IfcCivilElement`/`IfcSlab`/`IfcWall`/`IfcBuilding` | 严格确认题目指定的 IFC Schema 版本（IFC2x3 vs IFC4 vs IFC4.3），严禁在 IFC4 文件里混入 IFC4.3 独有类名导致校验器崩溃！ |
| **地方规划分区条例（Zoning Ordinance）** | Setbacks, Lot Coverage, Impervious Ratio, Parking | 建筑与构筑物严禁越过退距红线；建筑覆盖率 $\le \text{Max}\%$；总不透水率 $\le \text{Max}\%$；按建筑面积或班次人数核配普通车位及 ADA 无障碍车位 | 核实停车区、柴发混凝土坪和消防车道均计入**不透水面积（Impervious Cover）** |
| **IFC (International Fire Code)** | Sec. 503 & Appendix D | 消防车道最小净宽 $20\text{ ft}$ ($6.1\text{ m}$)，建筑高度 $>30\text{ ft}$ 时登高作业面净宽 $\ge 26\text{ ft}$ ($7.92\text{ m}$)；最大坡度 $\le 10\%$；典型最小内转弯半径 $25\text{–}28\text{ ft}$、外转弯半径 $45\text{–}50\text{ ft}$ | 死胡同消防车道超 $150\text{ ft}$ 必须设规范回车场（Hammerhead / Cul-de-sac） |
| **ADA Standards & 场地排水规范** | Accessible Parking & Site Grading | 车位总数对应法定 ADA 车位及 Van-Accessible 车位数；无障碍坡道坡度 $\le 1:12$ ($8.33\%$)；沥青/混凝土排水纵坡 $0.5\%$–$5\%$；建筑散水外坡 $\ge 2\%$（前 3 m） | 严禁出现任何指向数据中心主楼外墙的负坡（倒坡积水） |

---

## 三、输入数据解析协议与标准化 Schema

### 1. 强制提取清单
- **宗地与地形数据**：用地红线多边形顶点坐标、地役权与河道/湿地禁建带、原始地形高程点/等高线、市政道路接口坐标与标高、防洪基准高程（BFE）。
- **建筑与工艺设施清单**：数据主楼尺寸/高度/FFE、柴发院及储油设施尺寸与安全防火间距、变电站占地、冷却设备区、装卸月台与大门安保岗亭。
- **规划与 IFC 交付规格**：所有退距值、最大覆盖率、最大不透水率、停车配建公式、雨水滞蓄设计暴雨/有效容积要求、目标 IFC 版本号、单位制及必含属性集（Pset）要求。

### 2. 标准化场地总图与 IFC 编译参数 Schema（`site_t12.json`）

```json
{
  "ifc_config": {"schema": "IFC4", "length_unit": "METRE", "origin_offset_easting": 500000.0, "origin_offset_northing": 4000000.0, "true_north_deg": 0.0},
  "parcel": {"boundary_xy": [[0,0],[240,0],[240,180],[0,180]], "setbacks_m": {"front": 15.0, "side": 10.0, "rear": 10.0}, "max_coverage": 0.40, "max_impervious": 0.75},
  "grading": {"bfe_m": 98.0, "main_bldg_ffe_m": 100.5, "min_slope_pct": 0.5, "max_road_slope_pct": 6.0, "detention_req_m3": 3500.0},
  "elements": [
    {"id": "BLDG-DC1", "ifc_class": "IfcBuilding", "footprint_xy": [[40,40],[140,40],[140,100],[40,100]], "z_bot": 100.5, "height": 14.0, "impervious": true, "pset": {"Function": "DataHall", "FFE_m": 100.5}},
    {"id": "POND-01", "ifc_class": "IfcGeographicElement", "footprint_xy": [[180,15],[225,15],[225,55],[180,55]], "z_bot": 96.5, "height": 2.5, "impervious": false, "pset": {"Volume_m3": 3820.0}}
  ]
}
```

---

## 四、核心数学物理模型与几何/Schema 约束方程

### 1. 规划经济技术指标硬约束
设宗地总面积 $A_{\text{parcel}}$、合法可建包络多边形 $\mathcal{P}_{\text{buildable}} = \mathcal{P}_{\text{parcel}} \ominus \text{Setbacks} \setminus \mathcal{P}_{\text{easement}}$：
- **越界零容忍**：$\forall e \in \mathcal{E}_{\text{buildings/equipment}},\quad \text{Poly}(e) \subseteq \mathcal{P}_{\text{buildable}}$；
- **非重叠零碰撞**：$\forall e_i \neq e_j \in \mathcal{E}_{\text{surface\_footprint}},\quad \text{Area}(\text{Poly}(e_i) \cap \text{Poly}(e_j)) = 0$；
- **覆盖率与不透水率**：
  $$\text{Lot Coverage} = \frac{\sum A_{\text{roof}}}{A_{\text{parcel}}} \le \text{Max}_{\text{cov}}, \qquad \text{Impervious Ratio} = \frac{\sum A_{\text{roof}} + \sum A_{\text{pavement/pads}}}{A_{\text{parcel}}} \le \text{Max}_{\text{imp}}$$

### 2. 竖向排水势能与滞蓄池容积核算
- 散水坡度与防倒坡校验：建筑周界外扩 $3\text{ m}$ 处地面标高 $z_{\text{apron}} \le \text{FFE} - 0.15\text{ m}$，且沿排水路径单调递减流向滞蓄池进水口：$\nabla z \cdot \mathbf{u}_{\text{flow}} \le -0.005$；
- 滞蓄池有效容积（棱台法 / 分层面积积分）：
  $$V_{\text{det}} = \sum_{k} \frac{\Delta h_k}{3}\left(A_k + A_{k+1} + \sqrt{A_k A_{k+1}}\right) \ge V_{\text{req}}$$
  并保留至少 $0.3\text{ m}$ ($1\text{ ft}$) 顶面安全超高（Freeboard）。

### 3. IFC 坐标防精度抖动平移模型
若项目位于国家大地坐标系（如 UTM 坐标 $E \approx 5\times 10^5\text{ m}, N \approx 4\times 10^6\text{ m}$），直接写入顶点会导致 IEEE 754 单精度渲染器发生严重几何撕裂。必须设立本地原点偏移 $(E_0, N_0, Z_0)$：
$$\mathbf{x}_{\text{local}} = \mathbf{x}_{\text{world}} - \mathbf{x}_0$$
并将世界大地坐标基准精确记录在 IFC4 的 `IfcMapConversion` + `IfcProjectedCRS`（或 `IfcSite` 属性集）中，兼顾地理定位精度与三维可视化稳定性。

---

## 五、三段式精细执行流程（Plan → Execute → Verify）

### Phase 1：Plan（二维可行总图优化 + IFC 语义映射设计）
1. 先用 `shapely` 在二维平面求解全部建筑、设备院、消防环道、停车场与滞蓄池的无重叠布局，确保规划指标与转弯半径 100% 达标后再写 IFC 代码。
2. 明确制定 IFC 实体映射表：为每种要素选定目标 Schema 合法类、空间归属父节点、挤出/网格几何表达（`IfcExtrudedAreaSolid` / `IfcTriangulatedFaceSet`）、颜色样式（`IfcStyledItem` 区分建筑/道路/绿地/水池/设备，大幅提升三维可读性）与自定义工程属性集 `Pset_SiteDesignData`。

### Phase 2：Execute（竖向水力核算 + `ifcopenshell` 工业级编译）
1. **竖向与排水土方计算**：计算全场地网格高程、排水坡向矢量场、滞蓄池分级容积及粗略挖填土方平衡。
2. **程序化编译 `.ifc` 模型**：
   - 使用 `ifcopenshell.api` 规范初始化 `IfcProject`、`IfcUnitAssignment`（显式声明 SI 米制或题目指定单位）、`IfcGeometricRepresentationContext`（Model/Body 与 Axis）、`IfcSite`、`IfcBuilding`、`IfcBuildingStorey`；
   - 逐一编译红线边界、地形曲面（TIN 网格）、主数据楼体块与屋面设备平台、柴发院及发电机基础、变电站、沥青消防环道与转弯倒角、人行道与无障碍车位、围墙/门卫、雨水滞蓄池与主要排水管道；
   - 为每个实体注入清晰的 `Name`、`Description`、`ObjectType` 与结构化工程属性集（占地面积、顶底标高、功能分区、不透水属性、荷载/容积）。
3. **可视化自检出图**：使用 `matplotlib` 从解析后的 `.ifc` 实体几何直接绘制平面总图（叠加红线、退距虚线、消防环道、排水流向箭头）及东-西 / 南-北向竖向标高剖面图，直观确认无错位、无飞点。

### Phase 3：Verify（独立新对话 + 自动化 IFC Schema 与工程双审计）
1. 运行 `ifcopenshell.validate.validate(model, logger)` 确认 **0 条 Schema 致命错误**、0 条无效 GUID、0 个悬空未挂载实体。
2. 编写完全独立的逆向读取脚本：直接读取最终输出的 `.ifc` 文件（不依赖源 JSON！），反算所有实体的三维 Bounding Box、总占地面积、不透水率、消防车道最小净宽、最低 FFE 与滞蓄池容积，核对与设计报告 100% 吻合且量级无单位缩水（防止出现 0.1 m 迷你数据中心！）。

---

## 六、Python 科学计算与自动化校核工具链蓝图

```python
# 模块结构：t12_datacenter_site_ifc.py
# 1. validate_2d_zoning(site_cfg): 使用 shapely 校验退红线包含、要素零重叠、覆盖率、不透水率、转弯圆弧净空
# 2. solve_grading_and_detention(site_cfg): 计算场地坡度矩阵、验证建筑四周零倒坡、棱台法算滞蓄池有效容积
# 3. build_ifc_model(site_cfg, out_ifc): 使用 ifcopenshell.api 构建完整空间树、拉伸体/TIN 地形、颜色材质与 Pset 属性
# 4. audit_ifc_roundtrip(out_ifc, rules):
#    - 调用 ifcopenshell.validate 检查 Schema 合规
#    - 逆向遍历所有 IfcProduct 提取几何包围盒与 Pset，复核尺寸量级、无 NaN、零越界与规划指标达标
```

---

## 七、不确定性量化、敏感性分析与边界工况矩阵

| 边界工况 / 建模风险 | 潜在缺陷 | 应对方案 |
|---|---|---|
| **环境未预装 `ifcopenshell` 或版本差异** | 盲目写代码直接 `ImportError` | 在 Phase 1 首步即在 VM 检测 `python3 -c "import ifcopenshell; print(ifcopenshell.version)"`；如缺失可用 `pip install ifcopenshell`（无 sudo）或严格按 ISO 16739 STEP Physical File (SPF) 规范编写结构化生成器并自检 STEP 语法 |
| **原始地形高差大、需设挡土墙（Retaining Wall）** | 场地局部放坡会冲出红线或压占消防环道 | 核算放坡宽度（典型 $3H:1V$ 绿地坡），若侵占通道则在边界布设挡土墙实体（`IfcWall` / `IfcRetainingWall`）并标明墙顶/墙底标高 |
| **柴发院与主楼/红线噪音及防火退距** | 柴油储油罐与建筑外墙或红线过近违反 NFPA 30 / 环保噪音限值 | 在 `shapely` 约束引擎中单列柴发区与主楼/红线的最小安全防火与隔声退距 |
| **不同三维查看器对 `IfcTriangulatedFaceSet` 法线方向敏感** | 三角面片绕序错误导致地形渲染“穿模隐身” | 统一按右手定则（逆时针 CCW 向上）生成全部三角面片顶点索引并做单元法向量 $n_z > 0$ 断言 |

---

## 八、资深科学家与总工深度避坑清单

| 陷阱现象 | 工程 / BIM 根因 | 典型后果 / 误差量级 | 自动化拦截断言 |
|---|---|---|---|
| **1. IFC 单位头声明毫米但顶点按米写入** | `IfcSIUnit` 带 `MILLI` 前缀却写入 `100.0` | 数据中心缩小 **1000 倍**变成 10 厘米模型 | 逆向审计 `assert 20.0 < bldg_len_m < 500.0` |
| **2. 直接把百万级大地坐标写进局部顶点** | 超出 32 位浮点有效精度范围 | 在 BIM 查看器中图形严重抖动撕裂 | 强制平移至本地原点并用 `IfcMapConversion` 存偏移 |
| **3. 仅追求 IFC 语法合法却违反土木硬指标** | 压退红线、消防车拐不过弯、建筑倒坡淹机房 | 土木工程评分直接不合格 | `validate_2d_zoning()` 与防倒坡断言作为编译前置门禁 |
| **4. 实体全堆成无属性 `IfcBuildingElementProxy`** | 缺少空间结构树与 `Pset` 属性，无法机器查询 | 自动化评分脚本提取不到建筑面积/标高/功能 | 严格按标准空间树挂载并逐实体注入结构化 `Pset` |
| **5. 混用 IFC4 与 IFC4.3 专有实体类名** | 在 `FILE_SCHEMA(('IFC4'))` 中写入 `IfcRoad` | `ifcopenshell.validate` 直接报错无法打开 | 严格根据 `ifc_config.schema` 锁定合法实体白名单 |
| **6. 漏算停车区/柴发坪进入不透水面积** | 只把建筑屋面当不透水面积 | 严重低估不透水率（偏差 **25%–40%**）与雨水滞蓄量 | 所有建筑+道路+车位+设备基础均强制标记 `impervious=True` |

---

## 九、交付物标准结构模板与签发级规范

1. **交付件 A — 《数据中心场地设计 OpenBIM 模型》（`.ifc`）**：完整含空间树、地形、建筑、道路、停车、柴发/变电设施、围墙、滞蓄池、颜色样式与工程 `Pset` 的标准 STEP 文件。
2. **交付件 B — 《场地总图设计与 IFC 模型验证报告》**：
   - 经济技术指标汇总表（宗地面积、建筑占地与覆盖率、总不透水面积与占比、绿化率、普通/ADA 车位配建对比规范要求）；
   - 退红线、消防环道净宽/转弯半径与竖向防洪排水计算书（含滞蓄池分级容积与土方平衡）；
   - IFC 模型信息架构表（Schema 版本、坐标系偏移参数、空间层级树、实体分类统计与自定义 `Pset` 字典）；
   - `ifcopenshell.validate` 零报错验证日志、逆向包围盒审计表及平面/剖面校验图。

---

## 十、定量验收门禁与一票否决检查表

- **IFC Schema 与几何完整性**
  - [ ] **[一票否决]** `.ifc` 文件通过 `ifcopenshell.validate` 零致命错误，逆向脚本成功解析全部实体，尺寸单位与量级 100% 准确，无 NaN 坐标、无悬空实体。
  - [ ] 具备规范空间层级树、本地防抖动坐标系及清晰工程属性集（Pset）。
- **土木总图工程合规**
  - [ ] **[一票否决]** 全部退红线、覆盖率、不透水率、停车（含 ADA）、消防环道净宽与转弯半径、主楼防洪 FFE、建筑防倒坡与滞蓄池容积 100% 经代码量化校验达标。
  - [ ] 全部平面与三维实体零非法穿插重叠、零越界。
