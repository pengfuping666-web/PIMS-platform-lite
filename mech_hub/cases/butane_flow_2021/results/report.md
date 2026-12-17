# butane_flow_2021 — results

## 实验
- 常压流动反应器 + 同步辐射 VUV 光电离 TOF-MS，500–750 °C，11 个温度点 × 2 次重复。
- 数据为**相对离子信号**，不是绝对摩尔分数；m/z 28/29/30/42/44 存在同量异位素/碎片重叠。

## 模拟
- 等温定压 0-D 反应器（PFR 近似），0.5% n-butane，φ=1（O2 3.25%），Ar 平衡，τ=2 s，1 atm。
- 机理来自 `registry.json` 的 Top 3（结构评分），YAML 直接来自 `mechanisms/<id>/mech.yaml`。

## 结果（12 个稳定物种的平均 Spearman ρ）

| 机理 | mean ρ | species |
|---|---:|---:|
| galway_butane_2010 | **+0.511** | 12 |
| galway_aramcomech2p0_2016 | +0.485 | 12 |
| galway_aramcomech3p0_2018 | +0.450 | 12 |

关键物种（φ=1）：O2 +0.90、C4H10 +0.84、HCHO +0.77~0.91、CH3CHO +0.74~0.86；C4H8/C3H6 峰值差 25–50 °C；CO2 因 m/z 44 重叠未纳入。

## 文件
- `selection.json`：Top 3 及评分明细
- `comparison.csv`：逐物种 ρ、log-RMSE、实验/模拟峰值温度
- `comparison.png`：最佳机理的归一化曲线

## 注意
- 排名差异小于“未知 φ + 峰重叠 + 等温近似”的不确定度，不应据此重排前三名。
- 实验工况（O2 流量、压力、温度剖面）未记录在原始工作簿中；φ=1 是假设。
