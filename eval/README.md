# eval/ — 评测与数据交付

版本：2026-12-15；依据 `docs/methodology.md` v0.5、`docs/interface.md` v0.6 与 Issue #12。

本目录负责 workload 执行、原始数据整理、统计汇总和图表生成。性能结论必须来自可追溯的 `measured=true` 原始数据；skeleton 占位数据不得进入报告。详细操作步骤见 `eval/README-执行手册.md`。

## 1. 环境分层与数据边界

| 环境 | 目标环境 | 用途 | 数据用途 |
| --- | --- | --- | --- |
| L1 | Docker：Ubuntu 26.04 宿主 + openEuler 24.03 用户态 | Agent 功能闭环、契约与异常路径 | 趋势参考 |
| L2-bare | openEuler 24.03-SP3 + Linux 6.12.119 裸机 | 三基线性能、真实 sched_ext、主数据采集 | **主数据唯一来源** |
| L2-vm | openEuler 24.03-SP3 + Linux 6.12.119 OVA | 联调预演、三类 workload 冒烟 | 趋势参考 |
| L2-stock | openEuler 24.03-SP3 原生 6.6 | E_NOT_SUPPORTED 与降级兼容 | 兼容性证据 |
| L3 | Ubuntu 26.04 + Linux 6.12.119 | 跨发行版单 workload smoke | 附录 |

L2-bare 的 CPU 拓扑、P-core cpuset、governor、turbo、SwapUsed 和 scx 版本必须以数据机现场采集为准。不得把其他机器的 0-15 直接复制到 L2-bare。L2-vm、L3 的数据不得替代 L2-bare 主数据。

## 2. 交付物与实际指标

- `workloads/`：`latency.sh`、`throughput.sh`、`mixed.sh` 及对应 Python runner。
- `run_all.sh`：统一入口。一次执行顺序跑 latency、throughput、mixed 三类 workload，每类各自 `--reps` 轮并产出独立目录；当前没有单 workload 选择参数。
- `summarize.py`：生成环境指纹、合并每轮结果、计算 median / IQR。
- `plots/make_plots.py`：从 `summary.json` 生成图表；非 measured 结果不出图。
- `README-执行手册.md`：L2-bare 数据机执行步骤；`README-运行说明.md`：P1-0/D7/附录回执模板。

| workload | 实现 | 当前代码实际输出 |
| --- | --- | --- |
| latency | nginx + wrk2（默认 2500 rps、8 threads、64 connections） | `p50_us`、`p99_us`、`p999_us`、`error_rate`、`socket_timeout_count`、`requests` |
| throughput | 固定 600 文件 C 源码树 `make -j<N>` 并行编译 | `duration_s`、`cpu_util`、`cpu_util_scope`、`cpu_busy_cores`、`cpuset_cores`、`total_cores`、`jobs` |
| mixed | sysbench CPU + redis-benchmark | `redis_p50_us`、`throughput_eps`、`ctx_switch_count`、`elapsed_s`、`redis_elapsed_s` |

注意：mixed runner 输出 `redis_p50_us`，不是 p99；mixed 当前按 methodology §4 的 v1 口径执行（redis 无预热、只记 GET、ctx 全窗口仅趋势）。latency 的 `error_rate = non2xx / requests`，`socket_timeout_count` 解析自 wrk2 `Socket errors: ... timeout N`；旧字段 `timeout_rate` 已移除。throughput 的 `jobs` 取 `--cpuset` 内的逻辑 CPU 数，不再取全机 CPU 数；`cpu_util` 为 **system-wide** 口径（分母 `/proc/stat` 全系统），`cpu_util_scope` 标记为 `system-wide`。

## 3. 统一入口与参数

~~~bash
./eval/run_all.sh \
  --profile l2-bare \
  --baseline a \
  --mode real \
  --reps 5 \
  --cpuset "$P_CPUSET"
~~~

| 参数 | 含义 |
| --- | --- |
| `--profile l1/l2-bare/l2-vm` | 环境标签；旧值 `l3` 归一为 `l2-bare` 并告警，旧值 `l2` 拒绝（退出码 2）；real 模式下校验与本机形态一致 |
| `--baseline a/b/c` | A=原生 EEVDF；B=固定 scx_rusty；C=openEuler 6.6 原生 EEVDF |
| `--adaptive` | 检查 policy_service socket 并聚合已存在的 `run-rep-*` 摘要；不会自行启动 Agent |
| `--reps N` | 每个 workload 的重复轮数；正式矩阵为 5 |
| `--mode skeleton/real` | skeleton 生成占位数据；real 才执行负载 |
| `--cpuset LIST` | 现场确认的绑核集合；正式测试必须显式传入 |
| `--duration SEC` / `--warmup SEC` | 连续型负载 60 s 稳态 + 10 s 预热（仅首轮）；throughput 按批次完成计时，不使用 `--duration` |

脚本不会自动启动 nginx、Redis 或 Agent，必须按执行手册预先准备。基线 B 的固定 scheduler 由 harness 自动启动并只停止自己持有的 PID（需要 `SCX_BIN_DIR` 或 PATH 中的策略二进制与加载权限）；不接管外部 scheduler，不使用 `pkill`。

## 4. 结果目录（三目录布局）

~~~text
results/<YYYYMMDD-HHMMSS>-<profile>-<workload>-<policy-or-adaptive>/
├── env-fingerprint.json
├── parts/rep-<N>.json
├── raw/rep-<N>.json
├── summary.json
└── run-rep-<N>/             仅 adaptive：{decisions.jsonl, agent-summary.json}
~~~

- 一次 `run_all.sh` 产出三个目录（latency / throughput / mixed 各一个）。
- `env-fingerprint.json`：内核、发行版、CPU 拓扑、BTF、sched_ext、governor、turbo、scx 版本、profile、baseline、cpuset、build_tree 等。
- `parts/rep-<N>.json`：该轮该 workload 的原始结果；`raw/rep-<N>.json`：merge 后结果。
- `summary.json`：测量状态、预期/实际轮数、各指标 median / IQR、`metric_labels`、固定变量状态和自适应摘要字段。
- 图表由 `plots/make_plots.py` 生成，不默认落在结果目录。
- 当前 runner 不生成 `summary.csv`。

## 5. 数据真实性与验收

1. `mode=skeleton` 全部 `measured=false`，仅验证流程，不得进入报告。
2. `mode=real` 依赖缺失或负载失败时应非零退出，不得手工补值。
3. 正式五轮须核对 `reps_found == reps_expected == 5`，且结果目录包含 fingerprint、raw、summary。
4. 同时核对 `status=measured`、`measured=true`、`fixed_vars.applied`，并复核 kernel、distro、cpuset、governor、turbo。
5. 自适应的 switch_count、degradation_rate、degraded、failed 只从 `agent-summary.json` 读取；缺失时为 null，不得推算。
6. `run_all.sh --adaptive` 只检查 `/run/ace/policy.sock` 并聚合已有 `run-rep-<N>/agent-summary.json`；它不启动 Agent，也不代跑自适应端到端。端到端时序与轮次由 Issue #20 跟进，Issue #20 关闭前不得按已验收处理。
7. 可入报告的自适应轮次须满足 `degraded=false`、`failed=0`、`validate decisions` 退出码为 0；rollbacks 大于 0 时需说明；提前停止（`windows < requested`）的轮次不得与完整轮次合并统计。
8. 所有项目记录 PASS / FAIL / BLOCKED、命令、关键输出和日志路径。未执行项写 BLOCKED。
9. `run_all.sh` real 模式：`--baseline a` 要求 `/sys/kernel/sched_ext/state=disabled` 且无 owner，否则退出 3；`--baseline b` 由 harness 启动 `--policy` 并记录 PID，核对 `state=enabled` 与 `root/ops` 目标策略，结束时只停止自己的 PID；任一状态不符即退出 3，不接管、不 `pkill` 外部 scheduler。

## 6. 三基线与角色

- **A**：L2-bare openEuler 24.03-SP3 + 6.12.119，sched_ext 不加载，原生 EEVDF。
- **B**：同一台 L2-bare 数据机固定 scx_rusty，全程不切换。
- **C**：L2-stock openEuler 24.03-SP3 原生 6.6 EEVDF，仅作兼容性对照，不进入主性能结论。
- **Adaptive**：L2-bare 上 Agent + policy_service 自适应切换，单独保留 Agent 摘要和 decisions 日志。

角色边界按 Issue #12：C 负责 L2-bare 主数据、L2-vm 预演、采集与报告；A 负责 scx、A3 observer、D7 和内核问题；B 负责 L1、Agent 契约/单测、validate/replay 与证据审计。

## 7. Agent 摘要与数据质量

Agent 运行摘要采用 `docs/interface.md` schema 0.2。汇总时保留 `data_quality.verdict`、
`data_quality.reasons` 与 `data_quality.reportable`；旧 schema 0.1 或缺少
`data_quality` 的摘要不得当作完整样本。`summarize.py` 兼容每轮 `run-rep-<N>/agent-summary.json`
与旧布局（结果目录根部、`run-01/`）；每个 workload 独立启停 Agent 的生命周期接线
由 Issue #20 跟进，完成前不得声称 harness 已实现该能力。

仓库 `results/` 当前只有 `.gitkeep`，尚无已提交的正式测量结果；不得据此声称性能矩阵已完成。
