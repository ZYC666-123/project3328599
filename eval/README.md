# eval/ — 评测与数据交付

版本：2026-12-18；依据 `docs/methodology.md` v0.5、`docs/interface.md` v0.6 与 Issue #12/#20。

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

latency 的 wrk2 校准口径：wrk2 在前约 10.04 s（`CALIBRATE_DELAY_MS=10000` + 每线程连接错峰 5 ms）触发 `calibrate()` 并清空延迟直方图，故 `-d 60` 的 `p50_us/p99_us/p999_us` 来自校准后约 50 s 的 `Recorded Latency` 样本，而 `requests`、`error_rate`、`socket_timeout_count` 覆盖完整约 60 s 请求。不要把 wrk2 `Total count` 与 `requests` 的差值当作丢样本；报告须写明有效延迟窗口（详见 methodology §4.6）。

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
| `--baseline a/b/c` | A=原生 EEVDF；B=固定 scx_rusty；C=openEuler 6.6 原生 EEVDF（仅 6.6 内核 real 可跑，结果带 appendix 标记） |
| `--adaptive` | 检查 policy_service socket；real 模式按 workload×rep 启动/停止 Agent（固定 `config/profiles/l2.yaml`，只传 `--log run-rep-<N>-<workload>/decisions.jsonl`），逐轮校验 `validate decisions` 与摘要门禁；skeleton 只检查 socket、不启动 Agent |
| `--reps N` | 每个 workload 的重复轮数；正式矩阵为 5 |
| `--mode skeleton/real` | skeleton 生成占位数据；real 才执行负载 |
| `--cpuset LIST` | 现场确认的绑核集合；正式测试必须显式传入 |
| `--duration SEC` / `--warmup SEC` | 连续型负载 60 s 稳态 + 10 s 预热（仅首轮）；throughput 按批次完成计时，不使用 `--duration` |

脚本不会自动启动 nginx 或 Redis，必须按执行手册预先准备。基线 B 的固定 scheduler 与 adaptive real 模式的 Agent 由 harness 自动启动并只停止自己持有的 PID（需要相应权限/`SCX_BIN_DIR`）；不接管外部 scheduler，不使用 `pkill`。Agent 每个 workload×rep 单独启动，`AGENT_STEPS = WL_WARMUP + DURATION + 10`。

## 4. 结果目录（三目录布局）

~~~text
results/<YYYYMMDD-HHMMSS>-<profile>-<workload>-<policy-or-adaptive>/
├── env-fingerprint.json
├── parts/rep-<N>.json
├── raw/rep-<N>.json
├── summary.json
└── run-rep-<N>-<workload>/  仅 adaptive real：{decisions.jsonl, agent-summary.json,
                              lifecycle.json, agent.stdout.log, agent.stderr.log, validate.log}
~~~

- 一次 `run_all.sh` 产出三个目录（latency / throughput / mixed 各一个）。
- `env-fingerprint.json`：内核、发行版、CPU 拓扑、BTF、sched_ext、governor、turbo、scx 版本、profile、baseline、cpuset、build_tree 等；`appendix` 标记是否仅兼容性附录（baseline=c 为 true）。
- `parts/rep-<N>.json`：该轮该 workload 的原始结果；`raw/rep-<N>.json`：merge 后结果。
- `summary.json`：测量状态、预期/实际轮数、各指标 median / IQR、`metric_labels`、固定变量状态、`appendix` 标记和自适应摘要字段。基线 C 的结果目录段为 `c-6.6-eevdf-appendix`，`appendix=true`，不得与 L2-bare 主数据合并。adaptive 的 invalid 轮次列入 `agent_invalid_rounds`，其 rep 列入 `reps_excluded_invalid` 并从性能均值与 Agent 聚合中排除（`agent_rounds_valid` 只计可并入轮次）。
- 图表由 `plots/make_plots.py` 生成，不默认落在结果目录。
- 当前 runner 不生成 `summary.csv`。

## 5. 数据真实性与验收

1. `mode=skeleton` 全部 `measured=false`，仅验证流程，不得进入报告。
2. `mode=real` 依赖缺失或负载失败时应非零退出，不得手工补值。
3. 正式五轮须核对 `reps_found == reps_expected == 5`，且结果目录包含 fingerprint、raw、summary。
4. 同时核对 `status=measured`、`measured=true`、`fixed_vars.applied`，并复核 kernel、distro、cpuset、governor、turbo。
5. 自适应的 switch_count、degradation_rate、degraded、failed 只从 `agent-summary.json` 读取；缺失时为 null，不得推算。
6. `run_all.sh --adaptive --mode real` 在每个 workload×rep 前启动 Agent（`--profile config/profiles/l2.yaml --steps "$AGENT_STEPS" --interval 1 --log run-rep-<N>-<workload>/decisions.jsonl --quiet`）；workload 结束时 Agent 必须仍存活，再 `kill -TERM` + `wait`：退出码 0=正常、130=interrupted、其他=failed（保留 `agent.stderr.log`）。随后逐轮执行 `validate decisions` 并检查摘要 `windows == data_quality.requested_windows`、`reportable == true`、`failed == 0`、`degraded == false`；任一项不满足即写 `lifecycle.json` 标记 invalid，不入均值。skeleton 模式只检查 socket，不启动 Agent。trap 异常退出会向自建 Agent 发 SIGTERM。
7. 可入报告的自适应轮次须满足 `degraded=false`、`failed=0`、`windows == requested_windows`、`validate decisions` 退出码为 0，且 `lifecycle.json` 的 `round_status=ok`（无 lifecycle 的旧布局仅按摘要校验）；rollbacks 大于 0 时需说明；提前停止或 lifecycle invalid 的轮次不得与完整轮次合并统计。
8. 所有项目记录 PASS / FAIL / BLOCKED、命令、关键输出和日志路径。未执行项写 BLOCKED。
9. `run_all.sh` real 模式：`--baseline a` 要求 `/sys/kernel/sched_ext/state=disabled` 且无 owner，否则退出 3；`--baseline b` 由 harness 启动 `--policy` 并记录 PID，核对 `state=enabled` 与 `root/ops` 目标策略，结束时只停止自己的 PID；任一状态不符即退出 3，不接管、不 `pkill` 外部 scheduler。
10. `--baseline c` real 模式仅在 openEuler 6.6 内核执行（非 6.6 退出 3）；结果目录段为 `c-6.6-eevdf-appendix`，`env-fingerprint.json` 与 `summary.json` 标记 `appendix=true`，不与 L2-bare 绝对值合并。

## 6. 三基线与角色

- **A**：L2-bare openEuler 24.03-SP3 + 6.12.119，sched_ext 不加载，原生 EEVDF。
- **B**：同一台 L2-bare 数据机固定 scx_rusty，全程不切换。
- **C**：L2-stock（或 6.6 VM）openEuler 24.03-SP3 原生 6.6 EEVDF，仅作兼容性对照，结果标记 `appendix=true`，不进入主性能结论，不与 L2-bare 绝对值合并。
- **Adaptive**：L2-bare 上 Agent + policy_service 自适应切换，单独保留 Agent 摘要和 decisions 日志。

角色边界按 Issue #12：C 负责 L2-bare 主数据、L2-vm 预演、采集与报告；A 负责 scx、A3 observer、D7 和内核问题；B 负责 L1、Agent 契约/单测、validate/replay 与证据审计。

## 7. Agent 摘要与数据质量

Agent 运行摘要采用 `docs/interface.md` schema 0.2。汇总时保留 `data_quality.verdict`、
`data_quality.reasons` 与 `data_quality.reportable`；旧 schema 0.1 或缺少
`data_quality` 的摘要不得当作完整样本。`summarize.py` 扫描每轮
`run-rep-<N>-<workload>/agent-summary.json`（兼容 `run-rep-<N>/`、`run-01/` 与根目录旧布局），
并读取可选 `lifecycle.json` 校验 Agent 存活/退出码/validate 结果；任一不满足的轮次列入
`agent_invalid_rounds`，不进入均值。harness 已实现每个 workload×rep 独立启停 Agent 的生命周期（Issue #20 P0-1）。

仓库 `results/` 当前只有 `.gitkeep`，尚无已提交的正式测量结果；不得据此声称性能矩阵已完成。
