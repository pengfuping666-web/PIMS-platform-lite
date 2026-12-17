# mech_hub — 可筛选、可仿真的外挂式燃烧机理库

把 Galway、LLNL、ReSpecTh 三个来源的原始 Chemkin 包整理成**独立机理目录 + 轻量 JSON 索引 + Cantera YAML**。不合并超级机理，不做数据库服务；筛选只读索引，仿真按需加载单个 `mech.yaml`。

当前状态：**285 个去重机理，264 个已有可加载的 Cantera YAML（92.6%）**，整库 89 MB，原始 578 MB Chemkin 包不再是运行期依赖。

## 1. 最终文件系统

```text
mech_hub/
├─ README.md
├─ registry.json                 # 285 条运行期索引（339 KB），筛选只读它
├─ species_canonical.json        # 76 个标准物种（InChIKey / name:GROUP）
│
├─ mechanisms/                   # 285 个机理目录
│  └─ <mech_id>/
│     ├─ mech.yaml               # Cantera YAML；264 个存在，21 个缺失（见 §2.2）
│     ├─ species_map.json        # canonical <-> 机理内部名
│     └─ meta.json               # 来源、计数、元素、燃料统计、构建/修复记录
│
├─ cases/
│  └─ butane_flow_2021/
│     ├─ case.yaml               # 实验 + 反应器 + 选型条件（单文件驱动）
│     ├─ experiment.csv          # 74 物种 × 11 温度（500–750 °C）
│     ├─ README.md
│     └─ results/
│        ├─ selection.json       # Top 3 及评分
│        ├─ comparison.csv       # 逐物种 Spearman ρ / log-RMSE / 峰值温度
│        ├─ comparison.png
│        ├─ summary.md
│        └─ report.md
│
├─ tools/
│  ├─ selector.py                # 快速筛选 CLI（不 import Cantera）
│  ├─ run_case.py                # case.yaml -> 选型 -> 仿真 -> 对比
│  ├─ run_mech.py                # 对任意指定机理做仿真 + 对比
│  ├─ precompile_all.py          # 批量转 YAML（含修复与状态记录）
│  ├─ precompile.py              # 单个/少量转换的薄封装
│  ├─ reconcile.py               # 用磁盘上的 meta/mech.yaml 回填 registry
│  ├─ hub_report.py              # 生成 reports/mechanism_status.csv
│  ├─ ingest.py                  # 新增一个外部机理
│  ├─ build_hub.py               # 一次性迁移脚本（见 §8，勿在成品库上直接重跑）
│  └─ hubkit/species.py          # 标准物种字典 + 名称映射
│
├─ reports/
│  └─ mechanism_status.csv       # 285 行：状态、计数、修复标签、失败原因
│
└─ _build/                       # 仅构建期使用
   ├─ source_index.sqlite        # 349 条原始索引（去重前）
   └─ experiment_signals.csv     # 原始实验提取中间结果
```

原始 Chemkin 文件**不复制**进 hub；`meta.json.source_files` 与 `registry.json.raw_root` 指向只读原始库 `../_work/mechanism_pkg/Mechanism collection/`。该路径只在追溯或重新转换时需要，**筛选和仿真不需要**。

## 2. 覆盖与构建状态

### 2.1 总览

| 项目 | 数量 |
|---|---:|
| 原始候选（去重前） | 349 |
| 唯一机理 | **285** |
| 别名合并（重复） | 64 |
| 已预编译可加载 | **264**（92.6%） |
| 失败（原始文件损坏） | 21 |
| 来源 | Galway 32 / LLNL 37 / ReSpecTh 216 |
| 标准物种 | 76 |
| 整库大小 | 89 MB |

- 264 个可加载机理中，**207 个直接采用 ReSpecTh 自带的 Cantera YAML**，57 个由 `ck2yaml` 转换。
- 去重依据：反应式指纹 + 文件 SHA-256 + 同规模 Jaccard ≥ 0.98；保留顺序 Galway > LLNL > ReSpecTh。

### 2.2 构建修复记录（均写入 `meta.json.build`）

| 修复标签 | 数量 | 含义 |
|---|---:|---|
| `transport-omitted` | 10 | ck2yaml 报 `No transport data`，去掉输运后转换；0-D 不受影响 |
| `transport-stripped` | 7 | 某个集总/凝聚态物种的输运几何非法，删除全部物种输运数据 |
| `dropped-invalid-rate` | 3 | Cantera 判定 PLOG 在极低压下数学上不成立，删除该反应（共 7 条，逐条记录在 `dropped_reactions`） |
| `duplicate-flag-removed` | 2 | 原始 YAML 残留 `duplicate: true` 但实际无重复反应，移除该标记 |
| `source-yaml` | 207 | 直接使用源包自带 YAML，未重新转换 |

**删除反应是唯一会改变动力学的修复**，涉及：
- `galway_alkanes_pentane_isomers_2015`：1 条 `C2H3OO <=> CH3 + CO2`
- `respecth_butanol_merchant_2013`：2 条 `IBUOH <=> C3H7O-N2 + CH3`
- `respecth_methane_glarborg_2018`：4 条（PLOG 重复项）

若用于定量机理研究，应回到原始文件核对这几条反应，而不是直接使用修复后的 YAML。

### 2.3 仍失败的 21 个机理

这些机理的**原始文件本身**存在缺物种、热力学记录截断或段格式错误；已尝试 Fortran 指数修复、NASA 80 列记录补齐、热力学空行清理、PLOG 删除、重复标记清理、输运剥离等，仍无法通过 Cantera 解析。保留目录与失败原因，不伪装成功。

| 机理 | 原因 |
|---|---|
| `llnl_alkanes_2_2_4_4_6_8_8_heptamethylnonane_2009` | NASA 系数行格式不兼容 |
| `llnl_alkanes_2_methyl_alkanes_and_n_alkanes_2methylhexane151spec` | NASA 系数行格式不兼容 |
| `llnl_alkanes_2_methyl_alkanes_and_n_alkanes_c7c122methylalkanesc` | 缺失热力学 `c5h81ooh4-5o2`, `c5h81ooh5-4o2` |
| `llnl_alkanes_2_methyl_alkanes_and_n_alkanes_c7c202methylalkanesc` | 同上 |
| `llnl_alkanes_2_methyl_alkanes_and_n_alkanes_c82methylalkanesc8na` | 同上 |
| `llnl_alkanes_2_methyl_alkanes_and_n_alkanes_c82methylalkanesc8na_2` | 同上 |
| `llnl_alkanes_2_methyl_alkanes_and_n_alkanes_c8c16nalkanesv1mechc` | 同上 |
| `llnl_nheptane_v3p1` | 缺失热力学 `C5H81OOH4-5O2`, `C5H81OOH5-4O2` |
| `llnl_surrogates_gasoline_surrogate_chemdetailed` | 缺失热力学 `C5H81OOH4-5O2` 等 |
| `llnl_alkyl_carbonates_dimethyl_carbonate` | 热力学数字非法 |
| `llnl_aromatic_and_pah_formation_c1c4_mechanism_with_pah_formatio` | 热力学/反应段格式错误 |
| `llnl_aromatic_and_pah_formation_toluene_ethyl_propyl_butyl_benze` | 热力学数字截断（`E+ 0`） |
| `llnl_effect_of_no_addition_to_hydrocarbons_c1c4_hydrocarbons_wit` | 格式错误 |
| `llnl_organophosphorus_compounds_under_incineration_conditions` | 缺失热力学 `pofh[oh]`, `pof[oh]` |
| `llnl_surrogates_diesel_surrogate_detailed_and_reduced_chemsk163m` | NASA 系数行格式不兼容 |
| `llnl_surrogates_diesel_surrogate_detailed_and_reduced_xylenec12` | NASA 系数行格式不兼容 |
| `respecth_butanol_creck_2020_c5` | 缺失热力学 `C`, `CHEX` |
| `respecth_methane_gdf_kin_2012` | 缺失热力学 `HE` |
| `respecth_methane_konnov_2009` | REACTIONS 段格式错误 |
| `respecth_methanol_nox_eltepshrestha_2020` | 反应式含未声明物种 `CH2-1` |
| `respecth_methanol_nox_tian_2009` | 缺失热力学 `C` |

## 3. 快速筛选

两阶段漏斗：

1. **结构筛选（单次评分毫秒级；命令整体约 0.7 s，主要是 Python 启动）**：只读 `registry.json` 与 `meta.json`，不加载 Cantera。硬过滤燃料、目标类型、输运需求、NOx、碳氢限制、温度区间；再按燃料反应数、专属中间体数、机理规模、类别、完整性、年份、来源打分。
2. **Top K 加载**：只有进入前 K 的机理才 `ct.Solution`，失败会被记录并跳过。

```bash
cd /home/scientist/project2133005947957776385/ResearchSpace/mech_hub

# 只列可运行机理（推荐）
~/.venv/bin/python tools/selector.py --fuel butane --tmin 773 --tmax 1023 --top 8 --runnable

# 输出 JSON 供其他程序使用
~/.venv/bin/python tools/selector.py --fuel butane --top 20 --runnable \
  --json-out cases/butane_flow_2021/results/butane_top20.json
```

评分权重（可在 `tools/selector.py` 调整）：燃料反应 0.22、反应总数 0.16、专属中间体 0.18、规模 0.10、类别 0.12、完整性 0.10、年份 0.06、来源 0.06；`precompiled` +0.03，其他燃料声明 −0.25。

`--runnable` 只保留 `precompiled=true` 的机理，适合直接进入仿真；不加则允许把 21 个失败机理排进候选，由 `run_case.py` 跳过。

## 4. 对任意候选机理做 Cantera 仿真

`run_mech.py` 绕过 Top-K 选型，直接对指定机理跑同一套实验对比：

```bash
# 用 hub 内的 mech_id
~/.venv/bin/python tools/run_mech.py \
  --mech respecth_butanol_cai_2012_2 \
  --case cases/butane_flow_2021/case.yaml

# 或用外部 YAML 路径（同目录有 species_map.json 时自动读取；否则按标准物种字典临时映射）
~/.venv/bin/python tools/run_mech.py \
  --mech /path/to/mech.yaml \
  --case cases/butane_flow_2021/case.yaml \
  --out cases/butane_flow_2021/results/my_candidate
```

输出：`comparison.csv`、`summary.md`、`comparison.png`，以及控制台 JSON（物种数、反应数、平均 Spearman ρ、参与比较的物种数）。

实测（丁烷案例，12–13 个可比物种）：

| 机理 | 物种/反应 | 平均 ρ |
|---|---|---:|
| `galway_alkanes_natural_gas_to_including_nc5_2010` | 293 / 2928 | +0.539 |
| `respecth_butanol_creck_2020` | 254 / 7568 | +0.543 |
| `respecth_butanol_cai_2012_2` | 123 / 689 | +0.394 |

这些只是"任意候选可跑通"的抽查，不是选型结论；未参与 `results/selection.json` 的排名。

**案例兼容性**：机理必须包含 `case.yaml` 的反应物与平衡气（本例为 n-butane/O₂/Ar）。缺少 Ar 的机理（例如部分汽油替代机理）会报 `case incompatible`，这是物理不匹配，不应通过替换平衡气来掩盖。

## 5. 文件 schema（关键字段）

`registry.json` 每条：

```json
{
  "mech_id": "galway_butane_2010",
  "path": "mechanisms/galway_butane_2010",
  "meta": "mechanisms/galway_butane_2010/meta.json",
  "species_map": "mechanisms/galway_butane_2010/species_map.json",
  "mech_yaml": "mechanisms/galway_butane_2010/mech.yaml",
  "n_species": 230,
  "n_reactions_chemkin": 1328,
  "n_reactions_cantera": 2457,
  "fuels": ["butane"],
  "precompiled": true,
  "build_status": "ok"
}
```

`meta.json.build`：

```json
{
  "status": "ok",
  "tool": "source-yaml",
  "cantera": "3.2.0",
  "yaml_sha256": "...",
  "on_demand": false,
  "repair": "source-yaml",
  "dropped_reactions": []
}
```

- `counts.n_reactions_cantera` 可能大于 Chemkin 反应数（显式 `REV/` 会展开，如 1328→2457）。
- `species_map.json` 稳定物种用 InChIKey，激发态/集总组用 `name:GROUP`；只覆盖 76 个常用诊断物种，冷门自由基允许 `unmapped`。
- `regime / T_range_K / P_range_atm` 保持 `null`：原始包没有机器可读的验证范围，不伪造。

## 6. 丁烷案例

`cases/butane_flow_2021/case.yaml`：0.5% n-butane、φ=1、Ar 平衡、1 atm、τ=2 s、500–750 °C；等温定压 0-D 反应器（`PFR_0D` 近似）。

Top 3 的 12 个稳定物种 Spearman 趋势：

| 机理 | 平均 ρ |
|---|---:|
| `galway_butane_2010` | **+0.511** |
| `galway_aramcomech2p0_2016` | +0.485 |
| `galway_aramcomech3p0_2018` | +0.450 |

O₂ +0.90、C4H10 +0.84、HCHO +0.77~0.91；C4H8/C3H6 峰值差 25–50 °C；CO₂ 因 m/z 44 与 CH₃CHO/C₃H₈ 重叠未纳入。

**这是趋势一致性检查，不是定量验证**：实验为相对离子信号，φ 未记录，m/z 28/29/30/42/44 存在重叠。

## 7. 已知限制

1. **21 个机理不可运行**（§2.3），`selector.py` 默认仍可能排到它们；用 `--runnable` 或 `run_case.py` 跳过。
2. **修复会改变部分机理**：3 个机理各删了 1–4 条 PLOG 反应；17 个机理丢失/剥离输运数据。定量研究应核对 `meta.json.build`。
3. **0-D 等温近似**：忽略轴向温度/停留时间分布；真正的 `PlugFlowReactor` 需要质量流量与截面积。
4. **物种映射仅 76 个**：`run_mech.py` 实际可比物种数可能少于实验目标数（如 9/12）。
5. **实验定量化不足**：缺光电离截面、标气校准、实际配气与温度剖面。
6. **T/P 验证范围未结构化**：筛选只用结构特征，不声称覆盖某温度/压力区间。
7. **原始库路径**：`raw_root` 失效时仍可筛选和仿真；只有重新转换/追溯需要原始文件。

## 8. 新增机理与重建

新增一个外部机理（自动生成 YAML、物种映射、meta，并更新 registry）：

```bash
~/.venv/bin/python tools/ingest.py --id my_fuel_2024 \
  --mechanism /path/mech.inp --thermo /path/therm.dat --transport /path/tran.dat \
  --display-name "My fuel 2024" --source custom --category test --year 2024 --fuel-key butane
```

批量重建 YAML（已验证流程：6 分片并行 + 归并）：

```bash
for i in 0 1 2 3 4 5; do
  ~/.venv/bin/python tools/precompile_all.py --shard $i/6 --no-registry \
    --report reports/shard$i.csv > reports/shard$i.log 2>&1 &
done
wait
~/.venv/bin/python tools/reconcile.py
~/.venv/bin/python tools/hub_report.py
```

**关于 `build_hub.py`**：它是一次性迁移脚本，从 `_build/source_index.sqlite` 重建 285 个目录，会**清空 `mechanisms/`**（包括所有已转换的 YAML）。不要在成品库上直接重跑；如需从零重建，先备份 `mechanisms/`，重建后再跑上面的 `precompile_all.py`。

## 9. 交付给筛选智能体

只需要 `mech_hub/` 本身：

- 筛选：`registry.json` + 285 个 `meta.json`（亚秒级，不需要 Cantera）。
- 仿真：264 个 `mech.yaml` + `species_map.json`（不需要原始 578 MB 包）。
- 追溯/重转：才需要 `Data/Mechanism collection.zip` 或 `../_work/mechanism_pkg/Mechanism collection/`。

`reports/mechanism_status.csv` 可作为"哪些能跑、哪些不能跑、修过什么"的总表一并交付。