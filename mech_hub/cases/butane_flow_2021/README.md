# butane_flow_2021

## 实验
常压流动反应器 + 同步辐射 VUV 光电离 TOF-MS，n-butane 氧化，500–750 °C（11 个温度点 × 2 次重复）。
数据为相对离子信号，不是绝对摩尔分数。

## 输入
- `case.yaml`：反应物、反应器、实验目标、选型条件。
- `experiment.csv`：由 `丁烷卡峰积分物种表.xlsm` 的峰位 + `温度曲线/9.8-500` 原始谱自动积分得到；列 `species,canonical_id,temperature_C,signal_mean,signal_std,n`。

## 模拟
- 等温定压 0-D 反应器（`PFR_0D` 近似），0.5% fuel、φ=1、Ar 平衡、1 atm、τ=2 s。
- 机理来自 `registry.json` 的 Top 3（结构评分），只使用已预编译的 `mech.yaml`。

## 运行
```bash
cd ../..
~/.venv/bin/python tools/run_case.py --case cases/butane_flow_2021/case.yaml
```

## 结果
见 `results/report.md`、`results/summary.md`、`results/comparison.csv`、`results/comparison.png`。

## 假设与限制
- 工作簿未记录实际 O₂ 流量/压力/温度剖面；φ=1 是假设。
- 0-D 等温近似忽略轴向温度/停留时间分布。
- m/z 28（CO/C₂H₄）、29（HCO/C₂H₅）、30（HCHO/C₂H₆）、42（C₃H₆/C₂H₂O）、44（CO₂/CH₃CHO/C₃H₈）存在重叠；CO₂ 未纳入稳定物种。
- 因此只做趋势一致性（Spearman）比较，不做定量误差声明。