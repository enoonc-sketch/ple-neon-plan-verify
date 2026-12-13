# 任务书 T05：陆军设施 Division 26 电气规范

| 元数据维度 | 详细设定 |
|---|---|
| **任务编号 / 专业方向** | T05 / 电气工程（USACE / DoD 联邦军用设施施工技术规格书编制） |
| **责任角色** | 首席联邦设施规范专家兼资深注册电气工程师（PE / CCS — Certified Construction Specifier） |
| **核心学科理论域** | UFGS / SpecsIntact 规范工程架构、UFC 军用电气设计基准、图纸-规范-报审三元一致性（Consistency Verification）、联邦采购合规（BAA/TAA）与合同法指令语言 |
| **算力与时间预算** | 单题上限 6 h / 2 vCPU / 4 GB RAM（推荐分配：BOD/图纸/模板全量解析 60 min，图纸-规范-报审矩阵映射 60 min，Part 1/2/3 精细裁剪编制 120 min，Python 正则与交叉引用自动审计 60 min，缓冲 60 min） |
| **核心交付物** | 正式施工级《Division 26 电气技术规范》（UFGS 标准结构）+《报审项登记表（Submittal Register）》+《条款裁剪与图纸一致性核对矩阵》 |

---

## 一、物理本质、工程背景与决策边界

在美国陆军工程兵团（USACE）及国防部（DoD）基建体系中，施工图纸仅表达几何布置与拓扑关系，**技术规范（Specifications）才是具有最高法律与质量约束力的合同技术文件**——两者若发生冲突，联邦合同条款（FAR 52.236-21）通常明确规定**规范条款优先于图纸**。UFGS（Unified Facilities Guide Specifications）Division 26 覆盖所有供配电、接地、防雷、照明与试验要求，但标准母本是包含海量条件分支的“全能模板”。资深规范工程师的核心任务，是把母本转化为与具体陆军设施高度咬合、无歧义、零残留的**正式可执行施工规范**：

1. **精确去冗余与无漏洞覆盖**：项目图纸上出现的每一种电气设备、导管、导体、灯具与测试，在规范中必须有确切的产品标准、材质限定与验收判据；项目未涉及的系统（如中压开关柜、防爆设备、太阳能、医院隔离电源）必须彻底删净，绝不留“幽灵条款”导致投标人虚报风险溢价。
2. **军标（UFC）对民标（NEC）的刚性覆盖**：军用设施在可靠性、可维护性、抗电磁/抗震及寿命周期上远严于一般民用建筑（例如普遍强制全铜母排、严格限制铝导体与非金属护套线、强制独立第三方 NETA 试验与短路/配合/电弧闪光研究）。
3. **合同语言精确性（Contractual Precision）**：遵循 CSI / SpecsIntact 语法规范，采用祈使句或明确 `shall` 指令承包商，杜绝 `should / may / as approved / by others` 等诱发施工索赔的模糊措辞。

---

## 二、权威规范矩阵、版本差异与强制优先级

| 标准 / 规范 | 关键章节与条款 | 核心强制要求与军方特有规则 | 裁剪与审查注意要点 |
|---|---|---|---|
| **UFGS Division 26** | `26 00 00`, `26 05 00`, `26 08 00`, `26 20 00`, `26 24 16`, `26 51 00` 等 | 严格三段式结构：`PART 1 GENERAL`（References / Submittals / Quality Assurance）、`PART 2 PRODUCTS`、`PART 3 EXECUTION` | 必须 100% 清除所有模板方括号 `[...]` 与 `*** NOTE ***` 编者注 |
| **UFC 3-501-01** | Electrical Engineering (Core DoD Criteria) | 确立军用设施电气总纲：设计寿命、可靠性等级、短路/配合/电弧闪光研究要求、禁止/限制材料清单、能源计量（Advanced Metering） | 任何与民用 NEC 冲突处，以更严格的 UFC 3-501-01 为准 |
| **UFC 3-520-01** | Interior Electrical Systems | 室内配电强制细则：分支回路最小线径（典型 #12 AWG Cu）、全铜母排（Copper Bus）、导管类型限定（禁止特定薄壁/非金属管明敷）、接地与回路标识 | 务必核对题目设施类型（营房/维修库/指挥所/危险品库）对应的特殊章节 |
| **UFC 3-530-01** | Interior and Exterior Lighting Systems | 室内外 LED 照明光效、色温、显色指数、应急疏散照明、智能调光控制与室外暗夜防光污染要求 | 需同步匹配 ASHRAE 90.1 / 联邦节能令功率密度（LPD）要求 |
| **UFC 3-575-01 & NFPA 780** | Lightning and Static Electricity Protection | 雷电风险评估、避雷针/接闪带、引下线、接地网电阻限值与等电位联结 | 仅当风险评估或图纸要求配置防雷系统时保留，否则彻底裁剪 |
| **NFPA 70 (NEC) / 70E / NETA ATS** | Electrical Installation, Safety & Acceptance Testing | 电气安装安全底线、电弧闪光标牌张贴、独立第三方 NETA 认证测试机构交接试验 | 核对所有引用标准版本号与现行有效年份一致 |

---

## 三、输入数据解析协议与标准化 Schema

### 1. 强制提取清单
- **项目设计说明（BOD / Design Narrative）**：设施名称、陆军基地位置、用途与危险区域分类（普通场所 vs 潮湿/腐蚀/Class I Div 1-2 防爆）、地震设防类别（SDC）、可持续性/节能目标（LEED / Guiding Principles）、Buy American Act (BAA) 要求。
- **图纸设备与材料清单**：供电电压制式（480Y/277V、208Y/120V）、主断路器与盘柜额定电流及 AIC/SCCR、导管材质矩阵（室内明敷/暗敷/潮湿/直埋分别采用 EMT/RMC/IMC/PVC）、导体材质与绝缘类型（THHN/THWN-2/XHHW-2）、照明灯具表、计量与备用电源接口。
- **输入模板/既有草稿**：提取全部章节号、已列 `REFERENCES`、`SUBMITTALS`、`[bracketed options]` 及 `NOTE:` 块。

### 2. 标准化映射表 Schema（`spec_matrix_t05.json`）

```json
{
  "project": {"facility_name": "STR", "location": "STR", "voltage_systems": ["480Y/277V", "208Y/120V"], "sdc": "C", "hazardous_areas": false},
  "sections": [
    {
      "section_id": "26 20 00",
      "title": "INTERIOR DISTRIBUTION SYSTEM",
      "applicable_items": ["EMT", "RMC", "THHN/THWN-2 Cu", "Panelboards Cu Bus"],
      "excluded_items": ["Aluminum feeders", "NM-B cable", "Underfloor ducts"],
      "submittals": [
        {"sd_code": "SD-02", "item": "Panelboard Shop Drawings", "approval": "G", "para_ref": "2.4.1"},
        {"sd_code": "SD-06", "item": "Field Acceptance Test Reports", "approval": "G", "para_ref": "3.5.2"}
      ],
      "references_used": ["NFPA 70", "UL 67", "NEMA PB 1"]
    }
  ]
}
```

---

## 四、规范一致性数学模型与闭环集合约束

在规范工程中，高质量 UFGS 文本必须严格满足以下**四重集合双向闭合恒等式**（可通过 Python 自动化脚本 100% 机器验证）：

1. **标准引用双向闭合**：
   $$\mathcal{R}_{\text{listed\_in\_1.1}} = \mathcal{R}_{\text{cited\_in\_body}}$$
   （列出但正文未引用的标准集合 $\mathcal{R}_{\text{listed}} \setminus \mathcal{R}_{\text{cited}} = \emptyset$；正文引用但未列入 1.1 节的标准集合 $\mathcal{R}_{\text{cited}} \setminus \mathcal{R}_{\text{listed}} = \emptyset$。）
2. **报审项双向闭合**：
   $$\mathcal{S}_{\text{listed\_in\_1.3}} = \mathcal{S}_{\text{required\_in\_body}}$$
   且所有涉及结构安全、电气安全、核心主设备、短路/电弧闪光研究及最终验收试验的报审项必须强制带有政府审批标识 `; G`（Government Approval）。
3. **图纸-规范产品闭合**：
   $$\mathcal{P}_{\text{drawings}} \subseteq \mathcal{P}_{\text{Part2\_Products}}, \qquad \mathcal{P}_{\text{Part2\_Products}} \cap \mathcal{P}_{\text{non\_existent\_systems}} = \emptyset$$
4. **模板残留零容忍**：
   $$\text{Count}(\texttt{[...]} \cup \texttt{NOTE:} \cup \texttt{TBD} \cup \texttt{XX}) = 0$$

---

## 五、三段式精细执行流程（Plan → Execute → Verify）

### Phase 1：Plan（章节清单与裁剪决策矩阵）
1. 盘点本项目需要编制的全部 Division 26 章节号（如 `26 05 00`, `26 08 00`, `26 20 00`, `26 24 16`, `26 51 00` 等），确定每章保留与删除的子节。
2. 构建“图纸要素 → 规范 Part 2 产品条款 → Part 3 安装测试条款 → Part 1 报审项（SD-01 至 SD-11）”四联映射表。

### Phase 2：Execute（三段式条款精细编制）
1. **Part 1 — General（总则）**：
   - 精确编制 `1.1 REFERENCES`（按机构字母序排列：ANSI / ASTM / IEEE / NEMA / NFPA / UL，确保版本号准确且与正文 1:1 匹配）；
   - 精确编制 `1.2 DEFINITIONS / SYSTEM DESCRIPTION` 与 `1.3 SUBMITTALS`（严格按 USACE SD 分类：`SD-01 Preconstruction`, `SD-02 Shop Drawings`, `SD-03 Product Data`, `SD-06 Test Reports`, `SD-07 Certificates`, `SD-10 O&M Data`, `SD-11 Closeout`，关键项明确标 `; G`）；
   - 完善 `1.4 QUALITY ASSURANCE`（持证电工、NETA 独立测试机构资质、UL Listed 要求、抗震认证）与 `1.5 DELIVERY, STORAGE, AND HANDLING`。
2. **Part 2 — Products（产品与材料）**：
   - 严守 UFC 军用基线：明确全铜母排、最小线径 #12 AWG、导线绝缘等级（600 V THHN/THWN-2 或 XHHW-2）、导管适用场景矩阵（禁止裸露塑料管、潮湿/室外强制 RMC/IMC 或防水接头）、盘柜额定短路分断能力（完全串联额定 Series Rating 通常在 UFC 中受严控，优先采用全额定 Fully Rated！）、灯具性能参数与防篡改五金。
   - 明确写死具体技术数值，严禁出现“由承包商按现场情况决定”。
3. **Part 3 — Execution（施工安装与现场测试）**：
   - 精确规定安装高度、弯曲半径、抗震支吊架（UFC 3-310-04 / ASCE 7）、相位色标（480Y/277V：棕/橙/黄/灰/绿；208Y/120V：黑/红/蓝/白/绿）、永久雕刻标牌（Phenolic Nameplates）格式与回路打印目录卡；
   - 明确 `FIELD QUALITY CONTROL` 交接测试规程：600 V 电缆 1000 V DC 兆欧表绝缘电阻测试、接地系统三极法/钳表电阻测试、盘柜力矩校核、红外热成像扫描（带载 $\ge 30\%$–$50\%$ 或满载 2 小时后）及保护定值核验，每项均附明确合格红线数值。

### Phase 3：Verify（独立新对话 + 自动化正则合规扫描）
1. 运行 Python 规范审计脚本对全文逐章扫描，强制通过上述四重集合闭合检查（零方括号、零 `NOTE`、零孤立标准、零漏列报审、零模糊词）。
2. 人工+独立对话逐条抽查规范与图纸参数（电压、最大 AIC、导线材质、导管类型、照明电压）是否 100% 咬合。

---

## 六、Python 科学计算与自动化校核工具链蓝图

```python
# 模块结构：t05_ufgs_spec_linter.py
# 1. check_template_artifacts(text): 正则扫描残留的 [...]、*** NOTE ***、TBD、XXXX、未填空占位符
# 2. audit_references_bijection(text): 提取 1.1 REFERENCES 列表与正文所有标准号，输出孤立引用与漏列标准
# 3. audit_submittals_bijection(text): 提取 1.3 SUBMITTALS (SD-01..SD-11) 与正文报审要求交叉校验，
#    检查核心安全/测试/主设备是否标注 "; G"
# 4. check_contractual_language(text): 扫描模糊/禁用词 ("should", "may", "etc.", "as required by others")
# 5. verify_section_numbering(text): 校验 Part 1/2/3 与 1.1 / 1.1.1 / a. 层级编号连续无跳号
```

---

## 七、不确定性量化、敏感性分析与边界工况矩阵

| 边界工况 / 歧义点 | 合同与工程风险 | 专业规范处理对策 |
|---|---|---|
| **串联额定（Series Rating）vs 全额定（Fully Rated）** | 民用常靠串联额定省钱，但 UFC 3-501-01 对串联额定限制极严 | 默认要求所有盘柜断路器采用全额定（Fully Rated），且短路/选择性配合研究由专业 PE 签章提交 |
| **既有建筑改造接入（Renovation / Tie-In）** | 涉及既有带电系统停电割接、旧线拆除与既有盘柜兼容 | 增补 `EXISTING WORK` 与停电申请提前期（如 14–21 天）、LOTO 及临时供电保护条款 |
| **特种区域（潮湿、腐蚀、防爆或高抗震区）** | 普通 NEMA 1 外壳与 EMT 导管直接失效 | 按房间功能表精确分区指定 NEMA 3R/4/4X/7 外壳、PVC-Coated RMC 及防爆密封接头 |
| **引用标准年份与最新修订差异** | 引用早已废止的旧版标准会导致产品无法采购 | 遵循 UFGS 惯例在 1.1 节列明现行有效版本号（或依题目模板指定版本），正文仅引标准号不重复写年份 |

---

## 八、资深科学家与总工深度避坑清单

| 陷阱现象 | 规范 / 合同根因 | 典型审图后果 | 自动化拦截断言 |
|---|---|---|---|
| **1. 残留模板方括号 `[...]` 或编者注** | 直接拷贝 UFGS 模板未做全量清理 | USACE 审图一票否决直接退回 | `assert not re.search(r'\[[^\]]+\]|NOTE:|TBD', text)` |
| **2. REFERENCES 与正文引用不匹配** | 删了正文某设备却忘了从 1.1 节删对应 UL/NEMA 标准 | SpecsIntact 自动化检查直接报错 | `assert set(listed_refs) == set(cited_refs)` |
| **3. 报审清单漏标政府审批 `; G`** | 关键主设备、电弧闪光研究与测试报告未获政府审签权 | 施工期承包商自行审批劣质设备引发重大返工 | 强制规则校验安全与主设备报审项均含 `; G` |
| **4. 规范与图纸材料打架** | 图纸画了铝芯大截面进线，规范却一刀切禁用铝导体 | 引发高额变更索赔（Change Order） | 对比图纸设备/电缆表与 Part 2 导体条款 100% 映射 |
| **5. 错用模糊非指令词汇（should / may）** | 合同法中 `should` 无强制约束力，承包商可合法拒做 | 质量要求落空，无法追责 | 正则扫描并全部替换为明确祈使句或 `shall` |
| **6. 照搬民用 NEC 忽视 UFC 军标硬要求** | 如允许使用铝母排、#14 AWG 动力线或省略第三方 NETA 测试 | 不满足 DoD 军用基建合规要求 | 逐项核对 UFC 3-501-01 / 3-520-01 军方硬性清单 |

---

## 九、交付物标准结构模板与签发级规范

1. **交付件 A — 《Division 26 施工技术规范正文》**（按章节分节输出，每章严格遵循标准 UFGS 三段式）：
   - `SECTION 26 XX XX — [SECTION TITLE]`
   - `PART 1 GENERAL`：`1.1 REFERENCES`、`1.2 ADMINISTRATIVE REQUIREMENTS / SYSTEM DESCRIPTION`、`1.3 SUBMITTALS`、`1.4 QUALITY ASSURANCE`、`1.5 DELIVERY, STORAGE, AND HANDLING`
   - `PART 2 PRODUCTS`：`2.1 GENERAL`、`2.2`–`2.N` 各设备与材料精确技术条款、`2.X SOURCE QUALITY CONTROL`
   - `PART 3 EXECUTION`：`3.1 EXAMINATION`、`3.2 INSTALLATION`、`3.3 IDENTIFICATION & LABELING`、`3.4 FIELD QUALITY CONTROL`、`3.5 CLOSEOUT ACTIVITIES`
   - 末尾标准结束标记：`-- End of Section --`
2. **交付件 B — 《报审项登记表（Submittal Register）》**：`Section | SD Code | Submittal Item | Approval Authority (G / FIO) | Paragraph Ref | Timing`。
3. **交付件 C — 《条款裁剪与图纸一致性核对报告》**：汇总删除的非适用条款、补全的项目定制参数及自动化 Linter 零缺陷扫描证明。

---

## 十、定量验收门禁与一票否决检查表

- **自动化语法与闭环审计**
  - [ ] **[一票否决]** Python Linter 扫描确认：残留方括号 = 0、编者注 = 0、TBD 占位符 = 0。
  - [ ] **[一票否决]** `REFERENCES` 与正文引用 100% 双向闭合；`SUBMITTALS` 与正文报审要求 100% 双向闭合且关键项正确标注 `; G`。
  - [ ] 章节层级编号（1.1 / 1.1.1 / a.）连续无错乱，无模糊非指令措辞。
- **军标合规与图纸同步**
  - [ ] **[一票否决]** 规范中的所有电压等级、AIC/SCCR、导体/母排材质、导管类型与测试标准与题目图纸及 UFC 要求 100% 吻合，无“幽灵条款”。
  - [ ] 现场交接测试条款配有明确试验方法（NETA ATS）与量化合格限值。
