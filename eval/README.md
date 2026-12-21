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
- `compare_results.py`：跨基线汇总/对比多个 measured 结果目录（过滤不可报告目录、检查环境一致性、计算相对 A 的差值与噪声底，输出 JSON/Markdown/CSV；见 §9）。
- `audit_mixed_diag.py`：mixed 专项诊断包（`ace-mixed-*.zip` 或解压目录）证据与一致性审计（见 §8）。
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
| `--server-cpus LIST` / `--client-cpus LIST` | mixed 正式分核布局：Redis 服务端允许 CPU / redis-benchmark 绑定 CPU；两项必须同时给出，与 `--cpuset` 子集、互不相交、无共享 SMT 兄弟；sysbench/预热/nginx 仍用 `--cpuset`。省略时维持旧单 cpuset 行为 |
| `--duration SEC` / `--warmup SEC` | 连续型负载 60 s 稳态 + 10 s 预热（仅首轮）；throughput 按批次完成计时，不使用 `--duration` |

脚本不会自动启动 nginx 或 Redis，必须按执行手册预先准备。基线 B 的固定 scheduler 与 adaptive real 模式的 Agent 由 harness 自动启动并只停止自己持有的 PID（需要相应权限/`SCX_BIN_DIR`）；不接管外部 scheduler，不使用 `pkill`。Agent 每个 workload×rep 单独启动，不传 `--steps`，由 harness 在 workload 结束后以 `SIGTERM` 计划停止。

### mixed 正式分核布局（2026-12-21 起采用）

正式 mixed 采用与 A2 诊断一致的分核放置：Redis 服务端 `0-7`、`redis-benchmark` `8-15`，sysbench/预热/nginx 仍为 `--cpuset`（L2-bare 为 `0-15`）。换机必须先按现场拓扑确认两组不相交且无共享 SMT 兄弟，不能直接照抄。

```bash
# 先让 redis-server 所有线程实际亲和到 server 组（重启后需重做）
sudo systemctl start redis-server
RPID="$(systemctl show -p MainPID --value redis-server)"
for tid in /proc/"$RPID"/task/*; do sudo taskset -pc 0-7 "${tid##*/}"; done
grep -H Cpus_allowed_list /proc/"$RPID"/task/*/status   # 每个线程都应为 0-7

./eval/run_all.sh --profile l2-bare --baseline a --mode real --reps 5 \
  --cpuset 0-15 --server-cpus 0-7 --client-cpus 8-15
```

注意：`taskset -pc <PID>` 只改主线程亲和，不会更新已存在的 Redis 工作线程；必须按上面的循环对 `/proc/$RPID/task/*` 每个 TID 执行，或等价地通过 systemd 启动配置在进程创建前设好亲和。`run_all.sh` 会在跑任何 workload 前校验布局；real 模式同时通过 Redis `INFO server` 的 `process_id` 检查 `redis-server` 所有线程 `Cpus_allowed_list` 与 `--server-cpus` 一致，不匹配以 `E_REDIS_AFFINITY`（退出码 4）中止。配置写入三目录 `env-fingerprint.json` 与 `summary.json` 的 `mixed_placement`，`compare_results.py` 将跨目录漂移判为 `INVALID`。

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
- `env-fingerprint.json`：内核、发行版、CPU 拓扑、BTF、sched_ext、governor、turbo、scx 版本、profile、baseline、cpuset、`mixed_placement`、build_tree 等；`appendix` 标记是否仅兼容性附录（baseline=c 为 true）。
- `parts/rep-<N>.json`：该轮该 workload 的原始结果；`raw/rep-<N>.json`：merge 后结果。
- `summary.json`：测量状态、预期/实际轮数、各指标 median / IQR、`metric_labels`、固定变量状态、`appendix` 标记和自适应摘要字段。基线 C 的结果目录段为 `c-6.6-eevdf-appendix`，`appendix=true`，不得与 L2-bare 主数据合并。adaptive 的 invalid 轮次列入 `agent_invalid_rounds`，其 rep 列入 `reps_excluded_invalid` 并从性能均值与 Agent 聚合中排除（`agent_rounds_valid` 只计可并入轮次）。
- 图表由 `plots/make_plots.py` 生成，不默认落在结果目录。
- 当前 runner 不生成 `summary.csv`。

## 5. 数据真实性与验收

1. `mode=skeleton` 全部 `measured=false`，仅验证流程，不得进入报告。
2. `mode=real` 依赖缺失或负载失败时应非零退出，不得手工补值。
3. 正式五轮须核对 `reps_found == reps_expected == 5`，且结果目录包含 fingerprint、raw、summary。
4. 同时核对 `status=measured`、`measured=true`、`fixed_vars.applied`，并复核 kernel、distro、cpuset、governor、turbo；采用分核时核对 `mixed_placement` 为 `sysbench_cpus=--cpuset`、`redis_server_cpus`/`redis_client_cpus` 与现场一致。
5. 自适应的 switch_count、degradation_rate、degraded、failed 只从 `agent-summary.json` 读取；缺失时为 null，不得推算。
6. `run_all.sh --adaptive --mode real` 在每个 workload×rep 前启动 Agent（`--profile config/profiles/l2.yaml --interval 1 --log run-rep-<N>-<workload>/decisions.jsonl --quiet`，不传 `--steps`）；workload 结束时 Agent 必须仍存活，再 `kill -TERM` + `wait`：退出码 0=正常、130=interrupted、其他=failed（保留 `agent.stderr.log`）。随后逐轮执行 `validate decisions` 并由 `eval/adaptive_lifecycle.py` 检查摘要：`data_quality.requested_windows == null`（计划停止）、`requested_windows` 为空时按实际 `windows` 计算覆盖率、`observed_windows` / `usable_windows` 为正且覆盖率不低于 0.80、`reportable == true`、`failed == 0`、`degraded == false`；任一项不满足即写 `lifecycle.json` 标记 invalid，不入均值。异常早退（存活检查失败、非零退出码）、validate 失败或观测缺失仍判 invalid。skeleton 模式只检查 socket，不启动 Agent。trap 异常退出会向自建 Agent 发 SIGTERM。
7. 可入报告的自适应轮次须满足 `degraded=false`、`failed=0`、`reportable=true`、`data_quality.requested_windows=null`（harness 计划停止）、实际窗口覆盖率达标（observed/usable 对实际窗口）与 `validate decisions` 退出码为 0，且 `lifecycle.json` 的 `round_status=ok`（无 lifecycle 的旧布局仅按摘要校验）；rollbacks 大于 0 时需说明；仅显式 `--steps` 提前停止或 lifecycle invalid 的轮次不得与完整轮次合并统计。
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

## 8. mixed 专项诊断包审计

A 侧 `kernel/policy_service/mixed_ab.py` 产出的一次性诊断包（`ace-mixed-*.zip`，始终 `formal=false`）用以下命令审计：

~~~bash
python3 eval/audit_mixed_diag.py /var/tmp/ace-mixed-xxx.zip \
  --code-dir kernel/policy_service --out /tmp/mixed-audit.json
~~~

- 核对 `series.json` 的 `formal=false`、无重试的 A/B 顺序与 `BLOCKED`/`DIAGNOSTIC_ONLY` 一致性；校验 A/B 及轮前轮后指纹、脚本/二进制记录、绑核（server 0-15、client 0-9,12-15）、状态记录、内核日志、客户端 SET/GET、Rusty `mig=` 统计与采样完整性。
- `--code-dir` 必须指向生成该诊断包时实际使用的那三份脚本所在目录；PR #41（`fe090f8`，merge `b8041ee`）已合入 `main`，与 `ACE-mixed-AB-v2` 离线包一致，默认指向 `kernel/policy_service` 即可；若使用其他版本包则指向对应目录，避免脚本哈希误报。
- 退出码：`0` = 证据自洽且 `DIAGNOSTIC_ONLY`；`1` = 证据自洽但 `BLOCKED`；`2` = 证据缺失或不一致。B 轮清理尾样本等非阻断问题会列为 `warnings`，不掩盖。
- 该审计只针对专项诊断，通过也不代表正式矩阵解冻；正式轮次仍按 `docs/methodology.md` §8 与 `validate decisions` 验收。

## 9. 正式矩阵跨基线对比汇总

`eval/compare_results.py` 只读取已落盘的 `summary.json` 与 `env-fingerprint.json`，不执行负载、不补值：

~~~bash
python3 eval/compare_results.py results/ \
  --expected-reps 5 --profile l2-bare --out /tmp/ace-comparison
~~~

- 纳入条件：`status=measured`、`measured=true`、`profile=l2-bare`、`reps_expected == reps_found == 5`、`reps_excluded_invalid` 为空、`fixed_vars.applied` 为 true；adaptive 额外要求 `reportable=true`、`degraded=false`、`failed=0`、无 `agent_invalid_rounds` 且 `agent_data_quality != invalid`。
- 自动排除并列出原因：skeleton/占位、`appendix=true` 或 baseline C、重复的 workload×mode 目录、指纹核验不通过，以及环境漂移（kernel/distro/cpuset/profile/governor/turbo/system_state/nginx_config/`mixed_placement` 等跨目录不一致）。
- 汇总每个 workload 全部数值指标的 median / IQR（取 `summarize.py` 的统计值），对比 B、adaptive 相对基线 A 的差值与百分比，并以 **基线 A 的 IQR** 作为噪声底（`beyond_baseline_iqr`）；`direction=context` 的指标只作口径参考，不判定优劣。
- 输出（`--out` 目录）：`comparison.json`（完整报告）、`comparison.md`（对比表）、`comparison.csv`（逐指标逐模式明细）；不传 `--out` 时默认打印 Markdown，`--json` 打印 JSON。
- 退出码：`0` = COMPLETE（3 workload × 3 模式共 9 个组合齐全且无一致性错误）；`1` = PARTIAL（有可用组合但矩阵不全）；`2` = INVALID / NO_DATA（一致性错误、重复组合或无可用数据）。
- 该工具只是 B 侧自动汇总与自检，不替代人工审计；`COMPLETE` 也不代表正式矩阵已解冻，仍需按 methodology §8 与 D7/A2 的现场证据核对。
