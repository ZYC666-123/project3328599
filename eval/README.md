# eval/ — 评测与交付（负责人 C）

## 交付物

1. `eval/workloads/`：三套 workload 脚本
   - `latency.sh`：nginx + `wrk2 -R <定速>`，采集 p50/p99/p999 与超时率。
   - `throughput.sh`：大项目 `make -j16`，记录总耗时与 CPU 利用率。
   - `mixed.sh`：`sysbench cpu` + `redis-benchmark` 并发。
2. `eval/run_all.sh`：唯一入口，参数 `--profile l1|l3 --baseline a|b|c --adaptive --reps 5`。
   负责绑核、锁频、预热、采集、落盘，不修改 A/B 的代码。
3. `eval/plots/`：从 `results/*/summary.json` 生成图表（延迟分布、吞吐、切换次数）。
4. 文档与视频：设计文档、实现重难点、AI 使用说明、演示视频。

## 数据格式

```
results/<date>-<profile>-<workload>-<policy-or-adaptive>/
├── env-fingerprint.json    # docker/env-check.sh 产出
├── raw/rep-{1..5}.json     # 原始数据，全部保留
├── summary.json            # median、IQR、切换次数、退化率
└── *.png
```

只提交 JSON 与图片；二进制、qcow2、原始日志留在本地。

## 三条基线

- A：Ubuntu 7.0 内核，sched_ext 不加载（原生 EEVDF）。
- B：固定 `scx_rusty` 或 `scx_lavd` 全程不切。
- C：openEuler 6.6 原生 EEVDF（L2 虚拟机）。

方法论与固定变量见 `docs/methodology.md`；数据机是本机 Ubuntu 26.04（L3）。
