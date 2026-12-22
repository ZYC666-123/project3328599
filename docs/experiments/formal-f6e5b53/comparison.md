# ACE 性能对比汇总

- verdict: **COMPLETE**
- expected reps: 5; profile: l2-bare
- included: 9; excluded: 0; missing cells: 0

## 警告

- adaptive latency quality=warn: ['15699 backlog records skipped', '15770 backlog records skipped', '15840 backlog records skipped', '15911 backlog records skipped', '15982 backlog records skipped']
- adaptive mixed quality=warn: ['16114 backlog records skipped', '16185 backlog records skipped', '16256 backlog records skipped', '16327 backlog records skipped', '16397 backlog records skipped']
- adaptive throughput quality=warn: ['timestamp coverage 0.947 below 0.95', '1 timestamp gaps (max 2001 ms)', '16055 backlog records skipped', '16073 backlog records skipped', '16083 backlog records skipped', '16093 backlog records skipped', '16103 backlog records skipped']

## 对比表（中位数与 IQR；噪声底取基线 A 的 IQR）

| 负载 | 指标 | 方向 | A 默认 | B 固定 Rusty | 自适应 | B vs A | 自适应 vs A |
| --- | --- | --- | --- | --- | --- | --- | --- |
| latency | error_rate | lower | 0 (IQR 0, n=5) | 0 (IQR 0, n=5) | 0 (IQR 0, n=5) | n/a (Δ=+0, >A_IQR=no) | n/a (Δ=+0, >A_IQR=no) |
| latency | p50_us | lower | 819 (IQR 15, n=5) | 796 (IQR 15, n=5) | 864 (IQR 12, n=5) | -2.81% (Δ=-23, >A_IQR=yes) | +5.49% (Δ=+45, >A_IQR=yes) |
| latency | p999_us | lower | 1968.47 (IQR 10.76, n=5) | 1979.7 (IQR 25.94, n=5) | 1985.35 (IQR 7.53, n=5) | +0.57% (Δ=+11.23, >A_IQR=yes) | +0.86% (Δ=+16.88, >A_IQR=yes) |
| latency | p99_us | lower | 1779.4 (IQR 7.2, n=5) | 1809.8 (IQR 11.8, n=5) | 1807.8 (IQR 11, n=5) | +1.71% (Δ=+30.4, >A_IQR=yes) | +1.60% (Δ=+28.4, >A_IQR=yes) |
| latency | requests | context | 149992 (IQR 0, n=5) | 149992 (IQR 0, n=5) | 149992 (IQR 0, n=5) | +0.00% (Δ=+0, >A_IQR=n/a) | +0.00% (Δ=+0, >A_IQR=n/a) |
| latency | socket_timeout_count | lower | 0 (IQR 0, n=5) | 0 (IQR 0, n=5) | 0 (IQR 0, n=5) | n/a (Δ=+0, >A_IQR=no) | n/a (Δ=+0, >A_IQR=no) |
| throughput | cpu_busy_cores | context | 15.62 (IQR 0.01, n=5) | 15.63 (IQR 0.03, n=5) | 15.64 (IQR 0.01, n=5) | +0.06% (Δ=+0.01, >A_IQR=n/a) | +0.13% (Δ=+0.02, >A_IQR=n/a) |
| throughput | cpu_util | context | 49.26 (IQR 0.04, n=5) | 49.18 (IQR 0.1, n=5) | 49.29 (IQR 0.03, n=5) | -0.16% (Δ=-0.08, >A_IQR=n/a) | +0.06% (Δ=+0.03, >A_IQR=n/a) |
| throughput | cpuset_cores | context | 16 (IQR 0, n=5) | 16 (IQR 0, n=5) | 16 (IQR 0, n=5) | +0.00% (Δ=+0, >A_IQR=n/a) | +0.00% (Δ=+0, >A_IQR=n/a) |
| throughput | duration_s | lower | 9.029 (IQR 0.013, n=5) | 9.044 (IQR 0.01, n=5) | 9.042 (IQR 0.009, n=5) | +0.17% (Δ=+0.015, >A_IQR=yes) | +0.14% (Δ=+0.013, >A_IQR=no) |
| throughput | jobs | context | 16 (IQR 0, n=5) | 16 (IQR 0, n=5) | 16 (IQR 0, n=5) | +0.00% (Δ=+0, >A_IQR=n/a) | +0.00% (Δ=+0, >A_IQR=n/a) |
| throughput | total_cores | context | 32 (IQR 0, n=5) | 32 (IQR 0, n=5) | 32 (IQR 0, n=5) | +0.00% (Δ=+0, >A_IQR=n/a) | +0.00% (Δ=+0, >A_IQR=n/a) |
| mixed | ctx_switch_count | context | 841281 (IQR 4.492e+04, n=5) | 917686 (IQR 2.222e+04, n=5) | 1.03752e+06 (IQR 5.896e+04, n=5) | +9.08% (Δ=+76405, >A_IQR=n/a) | +23.33% (Δ=+196235, >A_IQR=n/a) |
| mixed | elapsed_s | context | 60.01 (IQR 0, n=5) | 60.01 (IQR 0, n=5) | 60.01 (IQR 0, n=5) | +0.00% (Δ=+0, >A_IQR=n/a) | +0.00% (Δ=+0, >A_IQR=n/a) |
| mixed | redis_elapsed_s | context | 18.35 (IQR 0.12, n=5) | 19.05 (IQR 0.15, n=5) | 19.05 (IQR 0.06, n=5) | +3.81% (Δ=+0.7, >A_IQR=n/a) | +3.81% (Δ=+0.7, >A_IQR=n/a) |
| mixed | redis_p50_us | lower | 239 (IQR 0, n=5) | 247 (IQR 8, n=5) | 247 (IQR 0, n=5) | +3.35% (Δ=+8, >A_IQR=yes) | +3.35% (Δ=+8, >A_IQR=yes) |
| mixed | throughput_eps | higher | 109397 (IQR 286.7, n=5) | 105042 (IQR 1706, n=5) | 104833 (IQR 518.1, n=5) | -3.98% (Δ=-4355.21, >A_IQR=yes) | -4.17% (Δ=-4564.43, >A_IQR=yes) |

说明：`>A_IQR` 表示与基线 A 中位数之差绝对值超过基线 A 的 IQR；`direction=context` 的指标仅作口径/趋势参考，不判定优劣。该表只汇总通过自检的目录，不替代人工审计；未完成全部 9 个组合前 `verdict` 为 PARTIAL。
