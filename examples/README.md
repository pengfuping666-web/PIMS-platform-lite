# Demo inputs

- `exp_case_demo.yaml`: methane oxidation on the real mechanism hub.
- `exp_data_demo.csv`: **SYNTHETIC DEMO DATA** generated from a Cantera
  simulation then deterministically perturbed. It is not a measured
  experiment and must not be cited as such.
- `exp_case_demo_pics.yaml`: raw-signal demo using real PICS curves for
  C4H8 isomers and a real butane mechanism. Its CSV is also
  **SYNTHETIC DEMO DATA**, not a measurement. It sets
  `normalization_mode: none` so the inversion is compared as an
  absolute concentration proxy; use `relative_sum` or
  `internal_standard` when no absolute reference exists.

Methane mechanism: `respecth_methane_konnov_2017`.

PICS demo mechanism: `galway_butane_2010`; photon energy 11.5 eV.
- `exp_case_butane_real.yaml`: **REAL** n-butane oxidation data
  (relative VUV TOF-MS ion signal, 500–750 °C) derived from
  `温度曲线/9.8-500` in the supplied archive; trend comparison only.
