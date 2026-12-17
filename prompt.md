# 项目构建与加固指令：化学反应动力学实验设计、PICS 定量与仿真比对平台（MVP v4）

## 1. 目标与真实数据面边界（严禁破坏已有资产）
你是一名严谨的科学计算软件架构师与 Python 工程师。请严格遵循本文档的**四层模块化单体架构**，构建或加固一套纯 Python 科学计算软件平台，打通**多机理动力学仿真**、**PICS 光电离截面定量**与**真实/合成实验比对**闭环。

### 已有数据面只读保护（最高优先级）
1. **已建成 PICS 数据库（`local_db/pics.sqlite`）**：
   - 包含 `species`、`species_alias`、`curve`、`curve_point`、`db_manifest` 5 张表及定量安全视图 `v_quant_pics_curves`（当前为 393 物种全部 `pending`、1,401 条曲线含 203 条 `estimated_flag=1`、31,163 个显式 `sigma_mb=0.0`、77 个 `validity_flag=0` 点）。
   - **严禁修改、重建或覆盖 `local_db/pics.sqlite`**，也**不要**在仓库中新建会覆盖真库的建库脚本；运行时一律以 `file:<encoded_path>?mode=ro` + `PRAGMA query_only = ON` 只读并发访问。
   - 安全视图对 `relative`/`arbitrary`/非光电离过程的隔离验证，必须使用 `tests/` 中与真实 DDL 完全一致的临时 SQLite 夹具。
2. **真实 285 套机理库（`mech_hub/`）**：
   - 直接只读接入真实库（`ready=264 / failed=21`，Schema 2.0 索引 + 兼容 v1 `build_status`，保留 `registry.source.json`）。
   - 严禁覆盖真实机理文件；边界测试（`failed` 隔离、全 `null` 元数据、集总物种、未映射自由基）使用 `tests/` 临时夹具覆盖。
3. **真实实验 vs 合成演示严格区分**：
   - 保留真实丁烷氧化实验案例（`examples/exp_case_butane_real.yaml` / `exp_data_butane_real.csv`，相对 VUV TOF-MS 离子信号，500–750°C，显式 `quantity: relative_ion_signal`）与合成验证案例（`exp_case_demo.yaml`、`exp_case_demo_pics.yaml`）。
   - 合成 CSV 首行、README、Artifact 元数据及 HTML 报告必须醒目标注 `SYNTHETIC DEMO DATA`；真实未定标实验报告必须醒目标注 `REAL EXPERIMENT — relative ion signal`，明确提示为趋势指标而非绝对摩尔分数误差。

---

## 2. 总体分层架构与强制目录

```text
project_root/
├── pyproject.toml                  # 兼容常见环境的合理版本下界 (Python 3.11+)
├── README.md
├── app/
│   ├── __init__.py
│   ├── config.py                   # [L3] 环境变量配置 (含 PICS_ALLOW_EXTERNAL_WORKSPACE=1 开关)
│   ├── schemas.py                  # [L3] 唯一边界契约 (Pydantic v2，全字段带 description)
│   ├── runner.py                   # [L3] 通用、惰性初始化 ProcessPoolExecutor 调度器
│   ├── services/                   # [L3] 业务服务层 + 唯一组合根
│   │   ├── __init__.py             #   ServiceContainer (支持 with 上下文管理器自动清理)
│   │   ├── design_service.py       #   [1] 机理统计/筛选 + 异步多机理仿真 + 合并落盘
│   │   ├── signal_service.py       #   [2] 4D 信号处理接口与基础实现
│   │   ├── quant_service.py        #   [3] PICS 只读检索 + 相对/内标反演 + CSV 导入
│   │   └── compare_service.py      #   [4] 分机理对齐(锚点桥接+N对1集总) + 指标/图/HTML报告
│   ├── tools/                      # [L2] 共享工具层
│   │   ├── __init__.py
│   │   ├── mech_selector.py        #   反应物硬过滤 + 可空元数据筛选 + 燃料归一化打分
│   │   ├── kinetics_tool.py        #   Cantera 无状态封装 (热边界一致、防重复解析与超时)
│   │   ├── db_query_tool.py        #   PICS 业务检索、质量排序与点表读取
│   │   ├── plotting.py             #   Plotly 图构建 (严格按 (source_id, species_id) 分组)
│   │   └── reporting.py            #   独立 HTML 报告 (唯一内联 plotly.js + 完整文献/许可表)
│   ├── algorithms/                 # [L2] 100% 纯函数科学计算算子 (严禁 I/O、数据库、引擎或 UI)
│   │   ├── __init__.py
│   │   ├── spectral.py             #   谱图定标 / 峰解卷积 / 4D 校正
│   │   ├── quantification.py       #   显式括号查表不外推插值 (0.0 vs NaN) + 相对/内标反演
│   │   └── curve_compare.py        #   N对1 集总(min_count=1) + 分机理对齐 + 趋势/绝对指标
│   ├── data/                       # [L1] 数据访问层 (返回纯 dict/DataFrame，不依赖 L3 schemas)
│   │   ├── __init__.py
│   │   ├── storage.py              #   原子落盘 + SHA-256 + .artifact.json sidecar 持久化
│   │   ├── mech_store.py           #   mech_hub/ 只读索引、species_map 与全量物种名缓存
│   │   └── db.py                   #   local_db/pics.sqlite 只读 URI + query_only 查询
│   └── interface/                  # [L4] 薄壳交互层 (严禁直接触碰 L1/L2 或直接 import plotly)
│       ├── __init__.py
│       ├── cli.py                  #   Typer CLI (with ServiceContainer，全命令支持 --json)
│       ├── mcp_stub.py             #   零副作用导出 Pydantic JSON Schema 的 Agent/MCP 工具层
│       └── gui/                    #   NiceGUI 前端 (惰性获取 services，读取 APP_HOST/APP_PORT)
│           ├── __init__.py
│           ├── main.py
│           ├── design_page.py      #   YAML + 动态反应器表单(含 isothermal 开关) + 异步轮询
│           ├── pics_quant_page.py  #   m/z与物种名双检索 + 多曲线反演表 + 相对/内标模式 + CSV导入
│           └── compare_page.py     #   读 sidecar 恢复完整元数据 + 对数轴切换 + 下载 HTML
├── scripts/                        # 离线运维脚本 (严禁被 app/ 反向 import)
│   ├── species_canonical_anchor.json # 完整 76+ 锚点物种字典 (mech_hub 与 pics.sqlite 弱耦合桥接)
│   ├── ingest_mech.py              #   容错入库/重索引 (写入 raw_names 供未映射物种回退)
│   └── init_demo_hub.py            #   生成/核验 examples/ 合成与真实案例，不破坏真实库
├── examples/                       # 含真实丁烷实验与合成验证用例
├── reproduce/                      # 可复现验收脚本与说明
├── figures/                        # 静态验收图输出目录
├── mech_hub/                       # [L1 :ro] 真实机理库 (清理旧脚本/构建垃圾，仅留静态数据)
├── local_db/                       # [L1 :ro] 已建成 pics.sqlite
├── workspace/runs/                 # [L1 :rw] 运行产物卷
└── tests/
    ├── conftest.py
    ├── test_architecture.py        # 独立 AST 边界 + 惰性进程池检查
    ├── test_algorithms.py
    ├── test_pics_db_and_quant.py
    ├── test_ingest_and_selector.py
    ├── test_kinetics_and_services.py
    └── test_cli_e2e.py
```

---

## 3. 架构红线（全部由 `tests/test_architecture.py` 自动断言）

1. **严格单向依赖**：
   - `app/algorithms/` 禁止导入 `os`, `pathlib`, `shutil`, `sqlite3`, `cantera`, `nicegui`, `typer` 及任何 `app.*` 模块。
   - `app/data/` 禁止向上依赖 `app.schemas`, `app.tools`, `app.services`, `app.interface`, `app.runner`, `cantera`。
   - `app/runner.py` 禁止直接导入 `app.tools.*`（必须接收通用顶层可 pickle callable + `kwargs`，以同时支持动力学仿真和未来 4D 谱图处理）。
   - `app/interface/` 禁止导入 `app.tools`, `app.algorithms`, `app.data`, `app.runner` 及 `plotly`；且禁止通过容器直接访问 `svc.store`、`svc.storage`、`svc.db`、`svc.runner`，一切交互必须走 4 个 Service 方法。
   - `app/` 严禁反向导入 `scripts/`。
2. **惰性进程池与资源零泄漏**：
   - `LocalRunner.__init__` 不得创建 `ProcessPoolExecutor`，仅在首次 `submit()` 时以 `spawn` 上下文延迟创建；`poll()` 中调用 `future.result()` 必须 `try/except` 兜底，子进程崩溃（如 `BrokenProcessPool`）须落盘 `status="failed"`。
   - `ServiceContainer` 实现 `__enter__`/`__exit__` 并统一注入 `PicsDB`、`MechStore`、`RunStorage`、`LocalRunner`。
   - `gui/main.py` 禁止模块顶层调用 `ServiceContainer.build()`，改用惰性 `get_services()`。
3. **环境变量与 Docker 外部卷兼容**：
   - 支持 `MECH_HUB_DIR`、`PICS_DB_PATH`、`WORKSPACE_DIR`、`SPECIES_ANCHOR_PATH`、`APP_HOST`、`APP_PORT`、`MAX_WORKERS`。
   - 当 `WORKSPACE_DIR` 指向项目外路径时默认回退 `<project>/workspace`，但设置 `PICS_ALLOW_EXTERNAL_WORKSPACE=1` 时必须放行外部卷路径。
4. **Artifact 元数据持久化（严禁磁盘重载失忆）**：
   - `RunStorage` 每次落盘 Artifact（`.parquet` / `.json` / `.html`）时，必须同步原子写入同名 `.artifact.json` sidecar（保存完整 `ArtifactRef` 含 `metadata`）。
   - `list_artifacts(run_id)` 必须读取 sidecar 恢复完整 `metadata`（确保 GUI `compare_page` 和独立 CLI `compare` 不会丢失 `case`、`quantity: relative_ion_signal`、`synthetic_demo` 等关键元数据）。

---

## 4. 关键物理与算法防坑规范（硬性要求）

### 4.1 多机理比对、插值方向与集总聚合（`app/algorithms/curve_compare.py` & `app/tools/plotting.py`）
- **严格支持多机理并行比对（`top_k >= 2`）**：
  - `align_curves(sim_df, exp_df, species_ids=None)` 必须按 **`(source_id, species_id)`** 分组对齐，并在输出表中保留 **`source_id`**、`sim_mapping_type`、`exp_mapping_type`、`mapping_type` 与 `pics_curve_id`。
  - **插值方向铁律**：统一将**仿真曲线插值到实验采样点**（`x_value` 以实验为基准，绝不把稀疏实验点插值到高密度仿真网格上虚增样本数）；超出仿真区间返回 `NaN`（不外推）。
  - `compute_metrics()` 按 `source_id` 分机理输出 `per_mechanism[mech_id].per_species`、`per_mechanism[mech_id].overall` 及按综合 `log_rmse` 排序的 `ranking: list[str]`（并保留 `sim_mapping_type` 与 `exp_mapping_type`）。
- **集总聚合防 `NaN` 变 `0.0` 与溯源不丢**：
  - `aggregate_lumped_experiment()` 对组分求和必须使用 `sum(min_count=1)`（全部缺测时保持 `NaN`，绝不变成 `0.0`）。
  - 虚拟 `lumped_sum` 行的 `pics_curve_id` 必须聚合保留参与求和的所有子组分 `curve_id`（分号分隔），确保指标表和报告每行都能追溯到 PICS 曲线。
- **多机理绘图不乱连**：
  - `build_sim_curves_fig()` 与 `build_exp_vs_sim_fig()` 必须按 `(source_id, species_id)` 分别生成 trace，不同机理用线型区分（实线/虚线/点划线），实验值用空心散点；支持 `log_y` 开关。
- **相对信号趋势比对**：
  - 当实验元数据 `quantity == "relative_ion_signal"` 时，按 `(source_id, species_id)` 对仿真与实验分别做单物种最大值归一化（`normalize_aligned`），启用 `detection_floor=0.01` 并计算 `log_rmse`、`mae`、`r2` 与 `spearman`。

### 4.2 机理筛选漏斗（`app/tools/mech_selector.py` & `app/schemas.py`）
- `SelectionPrefs` 必须支持：`top_k`, `max_species: int | None = 1500`, `allow_lumped: bool = True`, `allow_unknown_metadata: bool = True`。
- **Stage 1 硬过滤（仅 `status == "ready"`）**：
  - **反应物全覆盖硬过滤**：所有 `case.reactants` 必须能映射到该机理（通过 `mapped_core_species` 或 `raw_mech_name`），缺失任意反应物直接淘汰。
  - **可空元数据过滤**：“有则按 10% 容差硬过滤，无则根据 `allow_unknown_metadata` 放行并写入 `warnings`”。
  - `max_species` 过滤（若设置）。
- **Stage 2 精细打分**：
  - 燃料专精匹配：支持**多燃料**（取最高/均值，不覆写）及**别名标准化**（如 `n-butane` / `normal-butane` 自动归一化匹配 registry 中的 `butane`）。
  - 产物加权覆盖率：`exact=1.0`，`lumped=0.7`（`allow_lumped=False` 时不计分），`raw_fallback=0.7`。
  - 规模效率分：在覆盖率接近时**优先更精简的机理**（物种越少分越高，同分打破平局按 `n_species` 升序）。
  - 未映射物种回退：`ingest_mech.py` 在分库 `species_map.json` 写入全量 `raw_names`，`MechStore` 优先读 `raw_names` 并在缺失时回退轻量解析 YAML；若 case 含 `raw_mech_name`，Stage 1 不得因索引未命中而过早截断。

### 4.3 Cantera 物理模型一致性（`app/tools/kinetics_tool.py` & `app/services/design_service.py`）
- **`ReactorSpec` 统一热边界**：新增 `isothermal: bool = True`（默认等温 `energy="off"`，可显式设为 `False` 切为绝热 `energy="on"`），`PFR_0D_approx`、`PFR_1D`、`JSR`、`Batch` 四类模型全部统一遵守该开关。
- **逐模型数值规范**：
  - `PFR_0D_approx` / `Batch`：支持多温度点扫温（输出 `x_name="T_K"`）与单点时间演化（通过 `output_mode: "outlet" | "time_series"` 控制，输出 `x_name="time_s"`）。
  - `PFR_1D`：使用 `ct.FlowReactor`（遵守 `isothermal`），支持单温度轴向分布（`x_name="z_m"`）与多温度扫温出口（`x_name="T_K"`）。
  - `JSR`：CSTR 网络（`Reservoir` + `IdealGasConstPressureReactor` + 双向 `MassFlowController`），**复用已加载的 `ct.Solution`（`clone=True`）禁止重复解析 YAML**；优先 `advance_to_steady_state()`，失败时**重建干净网络**推进 `20 * tau` 并记录 warning。
  - **反应物映射唯一性**：`design_service` 解析反应物时，若一个 `canonical_id` 对应机理内多个内部名，禁止静默取 `names[0]`，必须报错提示通过 `raw_mech_name` 指定；构建期 warnings 必须保留并写入 `sim_curves` 元数据。

### 4.4 PICS 插值与相对/内标双模式定量（`app/algorithms/quantification.py` & `app/services/quant_service.py`）
- `interpolate_pics_sigma()` 采用显式 `np.searchsorted` 括号查表：超出 `[min(E), max(E)]` 返回 `NaN`；恰好命中节点原样返回（`0.0`→`0.0`, `NaN`→`NaN`）；区间任一端点为 `NaN` 则返回 `NaN`。
- `QuantFromSignalsRequest` 使用明确的 `normalization_mode: Literal["relative_sum", "internal_standard", "none"] = "relative_sum"`，配合 `reference_species_key: str | None` 与 `reference_mole_fraction: float | None`：
  - `internal_standard` 模式下严格执行 $X_i = X_{\text{ref}} \cdot \frac{S_i / (\sigma_i k_i)}{S_{\text{ref}} / (\sigma_{\text{ref}} k_{\text{ref}})}$，**绝不再叠加一次总和归一化把内标抵消**。
  - 强制校验 `selection.species_key == summary.species_key`。
  - 保留 `pics:<species_key>` 写入 `exp_quant.parquet`（未核验时），由 `compare_service` 统一经锚点桥接。

### 4.5 L4 交互层与 Agent 就绪（`cli.py`、`mcp_stub.py`、`gui/`）
- **NiceGUI**：
  - `design_page.py`：YAML + 动态反应器表单（含 `isothermal` 开关），异步轮询渲染多机理仿真图。
  - `pics_quant_page.py`：同时支持按 `m/z` 与按物种名/别名搜索；支持**多曲线列表**配置（一次勾选多物种 + 信号列 + 标定因子 + `normalization_mode`），以及已定量 CSV 导入。
  - `compare_page.py`：从磁盘加载 Artifact 时自动读取 sidecar 元数据（保留真实丁烷 `relative_ion_signal` 与工况信息）；提供线性/对数 Y 轴切换（通过 `CompareService` 获取 figure），展示分机理误差排名、PICS 文献/许可溯源表与 HTML 报告下载。
- **MCP / Agent (`mcp_stub.py`)**：
  - `tool_manifest()` 零副作用静态导出各工具完整的 Pydantic `model_json_schema()`（覆盖 `pics_search`, `design_select`, `design_sim`, `quant_run`, `compare`），Schema 字段名与 handler 入参 100% 一致。

---

## 5. 最终验收标准（全部执行并通过 `pytest -v`）

1. **架构边界与惰性池 (`test_architecture.py`)**：AST 检查全部通过；纯查询 CLI（`pics manifest --json`）确认零 `ProcessPoolExecutor` 创建。
2. **多机理端到端比对 (`test_kinetics_and_services.py` & `test_cli_e2e.py`)**：
   - 使用 `top_k = 2` 运行完整流水线，验证 `compare_metrics.json` 正确输出 2 套机理的各自误差与 `ranking`，`compare_plot.json`（< 200 KB）按 `(source_id, species_id)` 生成独立曲线。
   - 验证从磁盘重新 `list_artifacts()` 后再调 `compare_service.compare()`，不丢失 `case`、`quantity: relative_ion_signal` 和 `synthetic_demo` 元数据。
3. **筛选器与未映射回退 (`test_ingest_and_selector.py`)**：
   - 验证缺失反应物的机理被硬过滤淘汰；`n-butane` 在真实库中正确命中 `"butane"` 专精加分（`fuel_score == 1.0`）；未映射自由基通过 `raw_mech_name` 成功筛选与仿真；`allow_lumped=False` 与 `allow_unknown_metadata=False` 生效。
4. **物理口径与 PICS 溯源 (`test_algorithms.py` & `test_pics_db_and_quant.py`)**：
   - 验证四类反应器尊重 `isothermal`；JSR 稳态与 `20*tau` 回退不报时间倒退错；`lumped_sum` 对全 `NaN` 组输出 `NaN` 且保留子组分 `pics_curve_id`；`internal_standard` 模式准确恢复绝对摩尔分数；真实 `local_db/pics.sqlite` SHA-256 零变动。
5. **三条验收流水线全部复现通过**：
   - `exp_case_demo.yaml`（合成甲烷，标记 `SYNTHETIC DEMO DATA`）
   - `exp_case_demo_pics.yaml`（真实 PICS 曲线反演 + 3 个 `C4H8` 异构体 `lumped_sum` + 文献/许可表）
   - `exp_case_butane_real.yaml`（真实丁烷氧化相对信号 + `REAL EXPERIMENT` 趋势比对）
