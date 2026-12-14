# eval/ — 评测与交付（负责人 C）

## 交付物

1. `eval/workloads/`：三套 workload 脚本
   - `latency.sh`：nginx + `wrk2 -R <定速>`，采集 p50/p99/p999 与超时率。
   - `throughput.sh`：大项目 `make -j16`，记录总耗时与 CPU 利用率。
   - `mixed.sh`：`sysbench cpu` + `redis-benchmark` 并发。
2. `eval/run_all.sh`：唯一入口，参数 `--profile l1|l3 --baseline a|b|c --adaptive --reps 5 --mode skeleton|real`。
   默认 skeleton，只验证流程与数据格式；real 尚未接入，不生成伪造数据。不修改 A/B 的代码。
3. `eval/plots/`：从 `results/*/summary.json` 生成图表；skeleton 数据会跳过绘图。
4. 文档与视频：设计文档、实现重难点、AI 使用说明、演示视频。

## 数据格式

```
results/<date>-<profile>-<workload>-<policy-or-adaptive>/
├── env-fingerprint.json    # docker/env-check.sh 产出
├── agent-summary.json      # Agent 运行摘要 schema 0.2，data_quality 必须存在
├── decisions.jsonl         # 决策日志，validate decisions 必须 exit 0
├── raw/rep-{1..5}.json     # 原始数据，全部保留
├── summary.json            # median、IQR、切换次数、退化率、data_quality/reportable
└── *.png
```

只提交 JSON 与图片；二进制、qcow2、原始日志留在本地。骨架模式写入
`results/skeleton-<profile>-b<baseline>-<timestamp>/`，全部标记 `measured=false`，由 `.gitignore` 排除。

自适应轮次里，`eval/summarize.py` 会把 `agent-summary.json` 的
`data_quality.verdict` / `reasons` / `reportable` 复制到 `summary.json` 的
`agent_data_quality` / `agent_data_quality_reasons` / `agent_reportable`。旧 schema `0.1`
摘要没有这些字段，汇总里为 `null` 并写入 `agent_summary_note`，不得当作完整数据。

## 三条基线

- A：Ubuntu 6.12.119 内核，sched_ext 不加载（原生 EEVDF）。
- B：固定 `scx_rusty` 或 `scx_lavd` 全程不切。
- C：openEuler 6.6 原生 EEVDF（默认内核，L2-stock 虚拟机，兼容性对照）。

方法论与固定变量见 `docs/methodology.md`。当前 `eval/` 已提供 skeleton 骨架，可跑通
`run_all.sh`、单轮合并与汇总流程；真实负载、三基线原始数据与 `summary.json` 仍待补齐。
