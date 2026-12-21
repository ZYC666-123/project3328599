# 实验方法论（Methodology）

版本：v0.5 · 2026-12-14；2026-12-19 补录 §4.6 测量异常与 A 侧核查记录。任何性能数字离开本文件描述的约束都不进报告。

## 0. 本次修订

- **撤回“所有负载必须 60 s 稳态”的普适断言。** 60 s 是连续型负载的设计假设，不是有效性
  的推导结论；批次编译以“从 clean 到完成的耗时”为主指标，按其自然时长结束，不补睡、不循环。
  有效性改由重复性（5 次中位数/IQR）和差异是否超过噪声底决定。见 §4。
- 明确 CPU 利用率口径：当前 `eval/workloads/run_throughput.py` 取全系统 `/proc/stat`，
  在 32 逻辑 CPU 上绑 16 个 P 核时理论上限约 50%。该数字不得用来判断并行度不足；报告中
  必须标注 `system-wide`，或另行给出 cpuset 范围/进程 CPU 时间口径。见 §4.3。
- 增加每轮摘要与优雅停止约束：每轮固定 `decisions.jsonl` + 同目录
  `agent-summary.json`；harness 用 `SIGTERM` 停止 Agent，进程在窗口边界退出并落摘要；
  提前停止的轮次不得当作完整样本。见 §8。
- 新增 D7-safe 的 `config/profiles/l2.yaml` 模板（只含 `scx_simple` / `scx_rusty`），
  C 的数据机直接在其上覆盖 cpuset 和路径，不再从 l3 手工删策略。
- 运行摘要增加 `data_quality`（schema `0.2`）：C 必须用摘要里的观测覆盖率、
  时间戳连续性和源诊断证明本轮数据完整，不能只看决策数；`warn` 要在报告中列原因，
  `invalid` 不得入报告。字段定义见 `docs/interface.md` §6.2。
- 真实测试执行与数据采集统一由 C 负责：C 的 openEuler 裸机作为 L2-bare 数据机，负责环境、采集、结果与报告。
- B 不再跑完整性能矩阵，只保留 L1/Docker、契约/单测和验收审计；A 负责内核/scx 构建、D7/A3 修复，以及 C 没有 6.6 虚拟机时的兼容兜底。
- 主数据从 L3 Ubuntu 迁到 **L2-bare openEuler 裸机**；L3 Ubuntu 降为跨发行版对照（附录，不作为主结论）。
- 原因：B 只保留 Ubuntu+Docker 环境且不再承担完整测试后，`L3=Ubuntu 主数据`将没有执行者和数据机；官方主环境本来就是 openEuler，主数据放 L2-bare 更符合赛题要求。

## 1. 环境矩阵与职责

| 层级 | 环境 | Owner | 能验证 | 数据用途 |
| --- | --- | --- | --- | --- |
| L1 | Docker：宿主 Ubuntu 26.04（6.12.119），openEuler 24.03 用户态 | B（维护），A 提依赖 PR | 决策闭环、热切换、异常路径、openEuler 编译链 | 趋势参考 |
| L2-vm | openEuler 24.03-SP3 + 6.12.119（C 的 OVA） | C（没有虚拟机时由 A 承接） | 官方发行版联调、预演、真实热切换 | 趋势参考，不作主数据 |
| **L2-bare** | **openEuler 24.03-SP3 + 6.12.119（C 的裸机数据机）** | **C（执行/采集），B（验收）** | **sched_ext 闭环、真实热切换、p99/吞吐/能耗、切换正确性** | **主数据唯一来源** |
| L2-stock | openEuler 24.03-SP3 原生 6.6（C 的双启动/虚拟机；没有则由 A 承接） | C（或 A） | 官方默认内核兼容、降级模式 | 兼容性证据，不产 scx 性能数据 |
| L3 | 裸机 Ubuntu 26.04（`6.12.119`，B 的开发机） | B（只做小样本 smoke） | 跨发行版兼容、趋势对照 | 附录，不作主结论 |

官方要求是“最终代码应能在 openEuler 24.03-LTS-SP3 上正常编译、运行和测试”，并鼓励在其他
Linux 发行版上做兼容性验证；**没有锁定 6.6 内核**。因此 6.12 是主内核，6.6 原生只是默认内核
兼容选项，不是硬门槛。

一句话：**L2-bare 是官方环境主数据，L2-vm 是预演，L2-stock 是 6.6 保命绳，L3 是跨发行版附录。**
层级编号只表示环境，不表示优先级；主数据只看 L2-bare。

## 2. 数据机、硬件指纹与绑核

**数据机**：C 的 L2-bare openEuler 24.03-SP3 + 6.12.119 裸机。C 必须在 2026-12-11 前把
`lscpu`、内存、P/E 核拓扑、governor、no_turbo、taskset、scx 版本写入环境指纹，并同步给 B
更新本文件。**在指纹确认前，不得开始正式性能数据采集。**

B 的开发机（同时承担 L1 和 L3 跨发行版 smoke）实测：

```
CPU(s): 32        Model: Intel Core i9-14900HX（8 P 核 × HT + 16 E 核）
P 核（physical core 0–7）: logical CPU 0–15
E 核（physical core 8–23）: logical CPU 16–31
内存: 30 GiB
```

B 机的 `0-15` **只适用于 B 机**，不能直接复制到 C 的数据机。C 的数据机按实际拓扑确定
P 核全集；workload、Agent、采集器和 policy_service 必须绑定同一个集合，并写入
`env-fingerprint.json`。

```bash
lscpu -e=CPU,CORE,SOCKET,MAXMHZ,MINMHZ
cat /sys/devices/system/cpu/cpu0/topology/thread_siblings_list
nproc
```

- `config/profiles/*.yaml` 里的 `cpuset: "0-15"` 是 B 机默认值；C 必须通过 harness 的
  `--cpuset` 覆盖，或维护数据机自己的 profile，不得默认沿用。
- L2-bare 从 `config/profiles/l2.yaml` 起步：它的 `policy_map` 和 `learning.candidates`
  只含 D7 已管理的 `scx_simple` / `scx_rusty`。A 扩展 D7 allowlist 之前，C 不得把它改成
  `scx_lavd` / `scx_bpfland`，否则真实切换会被 D7 拒绝。
- 禁止把负载甩到 E 核：异构性会淹没调度器收益。
- 同一组实验内不得混用绑核集合；换绑核集合必须重跑整组基线。
- 数据窗口内关闭虚拟机、Docker 构建、IDE、浏览器等后台负载；`SwapUsed` 必须为 0，
  并保留 4–6 GiB 内存余量。

## 3. 三条基线

基线 A/B 在 C 的 L2-bare 数据机上完成；基线 C 在 L2-stock（6.6）上完成，
保证同一对比组内硬件、内核用户态、scx 版本一致。

| 基线 | 配置 | 回答的问题 |
| --- | --- | --- |
| A | openEuler 24.03 + 6.12.119，sched_ext 不加载（原生 EEVDF） | 相对默认调度器提升多少（主结论） |
| B | 同一台机器固定 `scx_rusty`（D7 只管理 simple/rusty），全程不切 | 自适应收益是否只来自某个专家策略 |
| C | openEuler 24.03 原生 6.6 EEVDF（L2-stock） | 交付默认环境是否退化（兼容性对照） |

- 基线 B 固定用 `scx_rusty`，与 D7 的真实策略目录一致；如需 `scx_lavd`，必须先在 D7 放开
  对应策略并通过真实切换验收，不能只在 mock 上比较。
- 基线 C 的 6.6 只作兼容性对照，不进入主结论；harness 仅在 6.6 内核执行基线 C，
  结果目录段为 `c-6.6-eevdf-appendix`，`env-fingerprint.json` 与 `summary.json` 标记
  `appendix=true`，不得与 L2-bare 主数据合并。如果 6.6 只能在虚拟机里跑，必须标注
  “VM 兼容对照”，不得与 L2-bare 的绝对值直接比较。
- 文档必须写明：“不同内核的 EEVDF 不完全可比，故主结论以基线 A 为准；6.6 只作兼容性对照。”

## 4. Workload 与测量协议

负载分两类：**连续型**（延迟、混合）按固定时间窗采样；**批次型**（编译）按任务自然结束
计时。不能把 60 s 稳态硬套到批次任务上。

| 名称 | 类型 | 命令骨架 | 主指标 | 测量协议 |
| --- | --- | --- | --- | --- |
| 延迟型 | 连续 | `nginx` + `wrk2 -R 2500 -t8 -c64 -d60` | p50/p99/p999、`error_rate`（HTTP 非 2xx 占比）、`socket_timeout_count` | 10 s 预热丢弃 + 60 s 测量窗口，5 次 |
| 吞吐型 | 批次 | 固定源码树 `make clean && make -j<N>` | **从 clean 到编译完成的耗时**；CPU 利用率仅辅助 | 1 次预热构建丢弃 + 5 次正式 clean build |
| 混合型 | 连续（不等长双负载） | `sysbench cpu` + `redis-benchmark` 并发 | redis **GET** p50、GET 每秒请求数、上下文切换（仅趋势） | sysbench 10 s 预热 + 60 s；redis 与 sysbench 同时启动、无预热、时长由 `-n`/吞吐决定；5 次 |

`N` 由数据机实际 P 核数确定并写入指纹，数据窗口内不得变化。跨轮取中位数与 IQR，
同时保留全部原始轮次，不得只留汇总值。

延迟型指标定义（固定口径）：

- `error_rate = non2xx / requests`；wrk2 的 `N requests in Xs` 已包含非 2xx 响应，
  不得再把 `non2xx` 加进分母；
- `socket_timeout_count` 来自 wrk2 输出 `Socket errors: connect N, read N, write N, timeout N`
  中的 `timeout N`，没有该行时按 0 记录；
- 正式验收要求 `socket_timeout_count == 0`（非 0 该轮作废并排查）；`error_rate` 不得再称作
  “超时率”，旧字段 `timeout_rate` 已移除。

混合型口径冻结为 v1（与当前 `run_mixed.py` 一致，不升级脚本）：

- `T_sb = duration`（sysbench 60 s）；`T_r = 2e6 / redis_rps`（`-n 1000000 -t set,get`，每项各 1M）；
  只有 `min(T_sb, T_r)` 为双负载重叠段；
- sysbench 先单独预热 10 s；redis 与 sysbench 同时启动、**无独立预热**；只记录 GET 的 p50 和
  requests/s，SET 只打印到 stderr 作交叉核对，不进入主指标；
- `ctx_switch_count` 覆盖整个 `T_sb`，无法拆出重叠段，只能作趋势参考；redis-benchmark `-q`
  只提供 p50，不提供 p99；不新增 sysbench `--threads`，不固定 redis 60 s 窗口。
  如需改变这些项，按口径 v2 处理并重跑 A/B/C。
- 正式 mixed 采用分核布局（2026-12-21 团队决定，沿用 A2 诊断 `ace-mixed-6sy2uu76` 验证过的放置）：
  在 L2-bare 上 Redis 服务端 `0-7`、redis-benchmark `8-15`，sysbench/预热/nginx 仍为 P 核全集
  `0-15`；两组必须不相交且无共享 SMT 兄弟，由 harness 校验并写入 `mixed_placement`。
  该决定只固定 CPU 放置，不改变上述 v1 指标定义与窗口口径。

### 4.1 连续型负载：60 s 是采样设计，不是有效性前提

延迟型在 2500 rps 下 60 s 约 15 万请求，p999 约 150 个样本，足以观察尾延迟；这是选择
60 s 的原因。若 p999 在 5 次间明显不稳定，应增加重复次数或延长窗口，并在报告中说明，
而不是把 60 s 当成“必须满足才有效”的门槛。混合型同理。

### 4.2 批次型编译：以完成时间为主指标

编译是有限任务，跑完即结束。3.03 s 的 clean build 是真实场景，不是“没跑够 60 s”的
无效样本；**不得为了凑 60 s 而补睡、循环或重复编译**。

每次正式轮次固定并记录：

- 源码树指纹：文件数、排序后的 SHA256 清单（或整树 tar 的 SHA256）、`CFLAGS`（含 `-O0`
  与 `volatile` 约束）、`gcc --version`、`jobs=N`、cpuset。
- 每轮先 `make clean`，再用单调时钟从启动计时到进程退出；失败轮次保留 stderr，不写伪数据。
- 预热构建 1 次并丢弃；正式 5 次，全部保留，报告中位数与 IQR。
- 若中位耗时过短（例如 < 1 s）或 `IQR/中位数 > 10%`，优先**扩大源码树或调整 N**，或增加
  重复次数；不要用拉长时间窗的方式制造“稳定”。扩展后必须重跑整组基线。
- `run_throughput.py` 的 `--duration` 对编译负载不生效，仅保留参数兼容；以 `duration_s`
  为准。

### 4.3 CPU 利用率口径：先看分母

当前 `eval/workloads/run_throughput.py` 的 `cpu_util` 来自全系统 `/proc/stat`：

```text
util = (1 - Δidle / Δtotal) × 100%
```

在 32 逻辑 CPU 的机器上只绑 0–15（16 个 P 核）时，理论上限约为 50%。因此
**49.1% 接近该口径的上限，不能据此判断“并行度不足”**。报告必须写明：

- `cpu_util_scope=system-wide`，并同时给出 cpuset 的逻辑 CPU 数/总逻辑 CPU 数；
- 若要判断 cpuset 内的并行度，应改用 cpuset 范围的 CPU 时间（如 `cpu.stat` 的
  `usage_usec`）或构建进程的 CPU 时间/墙钟比，并单独标注口径；
- 在口径修正前，吞吐结论以完成时间与 IQR 为准，不引用系统级利用率做因果判断。

### 4.4 有效性判据：重复性与噪声底

单轮数字不构成结论。每组至少 5 次；先跑基线 A 得到噪声底（建议用 IQR 或中位数绝对偏差），
策略间差异必须**大于噪声底**且在重复轮次中方向一致，才可写成“提升/退化”。若 IQR 重叠，
结论写“不显著”，不得挑最好一轮。`measured=true` 只表示测到了数，不表示差异可信。

### 4.5 原始记录最低字段

每轮原始 JSON 至少包含：`duration_s`、`cpu_util` 及其口径（当前脚本固定为 `system-wide`，
报告需显式注明；后续脚本再固化 `cpu_util_scope` 字段）、`jobs`、cpuset、源码树指纹、
编译器版本、起止时间戳、返回码/错误摘要。汇总层保留中位数、IQR、样本数和被剔除轮次及原因。

### 4.6 V6 联调异常与 A 侧核查记录（未冻结项）

V6 裸机联调 23/23 PASS、Windows 匹配归档复核返回 0；其数据属于 **integration-only**，
不计入正式 45 样本，也不能作为基线性能结论。当前记录如下：

- **Redis GET 下降**：A 侧核对 V6 数据，固定 Rusty 的 Redis GET 较默认下降 20.24%，
  自适应下降 21.28%；自适应计时段 162 次采样均为 Simple，目前没有证据表明下降由
  频繁切换导致。仍需 C 在独立诊断批次中按轮换顺序比较默认、固定 Simple、固定 Rusty、
  自适应，并保留 A 提供的落核/迁移/频率/cgroup 快照工具结果
  （见 `kernel/policy_service/redis-diagnostic.md`、`kernel/policy_service/diagnostics.md`、
  `kernel/policy_service/L2-bare-evidence.md`）。单次下降不得直接归因于调度策略。
- **HTTP 直方图缺口**：原因已定位为 wrk2 自身的校准清零，不是丢请求或超时。wrk2 在
  `CALIBRATE_DELAY_MS=10000` 加每线程连接错峰（每连接 5 ms；`-t8 -c64` 即 10.04 s）后
  触发 `calibrate()`，对延迟直方图执行 `hdr_reset()`；`complete/requests` 不清零。因此
  `-d 60` 时 `requests` 覆盖约 60 s，而 `Total count` 只保留校准后约 50 s 的延迟样本；
  149,992 与 124,904 的差值 25,088 正好约等于 10.04 s × 2,500 rps。10 s warmup 在
  10.04 s 前结束，未发生 reset，差值 8 为 8 个线程停止时在途请求未记录。
  结论：`p50/p99/p999` 是校准后约 50 s 样本的分位值，`error_rate` / `socket_timeout_count`
  仍覆盖完整测量请求；不得再把 `hist_count` 与 `requests` 的差值当作“直方图丢样本”。
  当前保持 `-d 60` 与 V6/基线 A 一致，正式报告必须写明有效延迟窗口；若改为 `-d 70`
  以获得完整 60 s 延迟样本，需团队冻结后整套 A/B/自适应重跑。
  完整延迟验收仍以 `socket_timeout_count == 0`、`error_rate = non2xx / requests` 和
  正式矩阵重测为准。
- **基线 A 单轮诊断复核（2026-12-19）**：入口提交 `6ce04f7`，`formal=false`、1 次重复；
  harness 退出码 0，`latency` / `throughput` / `mixed` 均 `measured=true`，before/after
  状态一致（`sched_ext=disabled`、`turbo=0`、32 核 governor 均为 performance、observer
  active），包内 55 个文件摘要全部匹配；服务端 320 个 placement 样本无缺失，服务线程和
  压测客户端允许 CPU 均在 0–15。本轮仅作同条件诊断参考，不计入正式 45 样本；基线 B
  前仍需对齐 wrk2 真实二进制与指纹 hash、nginx 活跃配置指纹以及干扰项目标状态。
- **cpu.weight 与 watchdog 源码核查**：scx v1.0.10 的 simple/rusty/lavd/bpfland 以及
  `scx_ace` 均未注册 `cgroup_set_weight`；组级 `cpu.weight` 效果标记为“未验证”，不能用
  写入/读回成功证明分配生效。watchdog 超时值与退出归因按
  `kernel/policy_service/diagnostics.md` 的源码值和日志链路核对。
- **系统干扰项与实际落核**：正式采集仍按 §5 第 8 条；V6 及下一轮诊断中服务端、压测端、Agent、
  observer 的实际绑核及 `irqbalance` / `tuned` / THP 状态必须在下一轮诊断与正式演练中
  重新确认，并写入 `env-fingerprint.json` 与采集日志。
- **mixed 正式分核决定（2026-12-21）**：A2 分核诊断包 `ace-mixed-6sy2uu76` 通过审计
  （`DIAGNOSTIC_ONLY`、`formal=false`、errors=0；A 141 窗口全 disabled，B 140 窗口全
  enabled/rusty；无 watchdog/stall；Redis server `0-7`、client `8-15`；恢复读回通过），
  现有证据已足以确定正式放置，不再追加诊断轮。正式 `run_all.sh` 通过
  `--server-cpus`/`--client-cpus` 在三种模式下统一采用该布局，并在 real 模式启动前
  校验 redis-server 实际亲和；诊断单轮读数只证明放置可行，不作为性能提升结论。
- **冻结边界**：上述 Redis/HTTP/干扰项问题未闭环前，不把 V6 诊断或单次读数写入主结论；
  `config/profiles/l2.yaml` 的规则/阈值保持冻结，正式 45 样本与 B 的验收审计仍按 §8 执行。

## 5. 固定变量（不固定就没有可比性）

1. **CPU governor**：`cpupower frequency-set -g performance`。
2. **Turbo**：BIOS 关闭，或 `echo 1 > /sys/devices/system/cpu/intel_pstate/no_turbo`。
3. **绑核**：workload、Agent、采集器全部限制在数据机确认的 P 核集合。
4. **散热**：连续型负载 60 s 采样和批次编译的连续 clean build 都会触发降频；垫高散热、
   空调直吹，记录 package temperature，并在原始数据中保留温度采样。
5. **后台**：测试期间关闭 IDE、浏览器、容器构建、虚拟机等宿主负载。
6. **内存**：`SwapUsed=0`，空闲内存至少 4–6 GiB；`make -j<N>` 的 N 在 dry run 阶段固定。
7. **内核与 scx 版本**：全链路统一 6.12.119 + scx v1.0.10（见 `docs/kernel-decision.md`），
   `env-fingerprint.json` 落到每次结果目录；6.6 只用于兼容性冒烟。
8. **系统干扰项**：正式采集窗口内 `irqbalance` 停止、`tuned-adm off`、THP 设为 `madvise`；
   关闭 tuned 后必须重新确认 `governor=performance`、`turbo=off`。三项的原值、目标值和恢复方式
   写入指纹与采集日志；A/B/C 必须使用一致状态，无法执行时记录为 unavailable 并全组采用同一
   可复现状态，不得混用不同状态的数据。

## 6. 容器与虚拟机的数据边界

- 容器共享宿主内核：scx 能真实加载，`/sys/kernel/sched_ext` 挂载即可用；
  但宿主其他进程、`--cpuset-cpus` 缩减、全局调度域污染使绝对值不可信。
- 虚拟机：虚拟化开销不可忽略；C 的 6.12 OVA 只用于 L2-vm 联调、预演和趋势参考，
  不作为主数据；L2-bare 主数据取 C 的 openEuler 裸机。
- L3 Ubuntu 只做跨发行版小样本 smoke（1 workload × 1 次），由 B 执行并标注“附录”；
  不跑 45 轮矩阵，不参与主结论。
- 折中写法（报告可直接引用）：
  > “同一套 harness 在 L1 与 L2-bare 各跑一遍。同一策略的相对收益差在 5% 以内且趋势一致，
  > 说明容器环境复现了裸机的相对趋势；绝对数值以 L2-bare 裸机为准。”
- 数据窗口内不要在数据机上运行 6.6 虚拟机；6.6 测试安排在窗口之外，或由 A 在另一台机器完成。

## 7. 降级模式的验证

- 触发条件：`E_NOT_SUPPORTED` 或 `/status.fallback=true`。
- 动作：停止 scx 切换，标记 `degraded` 并写日志。profile 中 `degradation.enabled=true` 时，
  还会向已存在的目标 cgroup 写 `cpu.weight` / `cpu.max`；默认关闭，Agent 不创建 cgroup，
  也不迁移进程。写入结果（路径、写入项、错误）随事件记录到 `degradation` 字段。
- 验证：在 L2-stock（openEuler 6.6 默认内核）上执行 `agentctl run --profile l2-degraded`，
  确认进程不崩溃、日志含 `degraded=true`、演示可继续；若要验收真实 cgroup 写入，需先创建
  目标 cgroup、以足够权限运行，并在报告中记录实际的 `degradation.writes`。默认配置下只能
  报告“已停止 scx 切换并标记降级”，不能写成已执行 cgroup 管控。
  此为官方默认环境的兼容保命绳。
- 除降级路径外，`act.cgroup` 工具可显式对 `resource_control.allowed_paths` 中的已有
  cgroup 写 `cpu.weight` / `cpu.max`；默认关闭，不创建 cgroup、不迁移进程。它用于演示
  和受控运维，不是自动闭环的默认动作。
- 学习路由默认仍用二值奖励（通过 +1 / 失败 -1），保证基线可复现；需要成本敏感奖励时
  显式设置 `learning.reward_mode=graded`，用验效 `score`（按 `max_regression_pct` 归一化）
  训练 bandit，并在报告中注明该轮使用了非默认奖励模式。

## 8. 结果目录与验收

```
results/<date>-<profile>-<workload>-<policy-or-adaptive>/
├── env-fingerprint.json    # 所有基线必填：内核、scx、BTF、CPU 拓扑、cpuset、实际 sched_ext state/ops、目标策略、VM/内存状态
├── raw/                    # 所有基线必填：原始 JSON，保留全部 5 次
├── summary.json            # 所有基线必填：中位数、IQR、指标口径
├── *.png                   # 所有基线必填：图表
├── agent-summary.json      # 仅自适应必填：Agent 运行摘要 schema 0.2，含 data_quality 可信度判定
└── decisions.jsonl         # 仅自适应必填：路由/回滚/降级决策日志，validate decisions 校验
```

`results/` 只提交 JSON 与图片，不提交二进制、qcow2、OVA 或原始大日志。

- **C**：执行 L2-bare / L2-vm / L2-stock 与真实验收，产出数据、图表和报告初稿。
- **A**：提供 scx/observer 构建产物与安装说明，修复 kernel/scx 问题；C 无 6.6 环境时承接 L2-stock。
- **B**：维护 L1、契约/单测与 validate 工具；审计 C 的指纹、JSONL、decisions/summary 与证据目录，
  必要时做 1 轮独立复跑。B 不重复跑完整矩阵。

验收线分两类：

- **固定策略基线 A/B/C**：每个结果目录必须含 `env-fingerprint.json` / `raw/` / `summary.json` /
  `*.png`；`env-fingerprint.json` 必须记录实际 `sched_ext_state`/`sched_ext_ops`、目标策略和
  `cpuset`。固定策略基线没有 Agent，**不要求也不得伪造** `agent-summary.json` / `decisions.jsonl`。
- **自适应轮次**：必须含 `env-fingerprint.json` / `raw/` / `summary.json` / `*.png` /
  `agent-summary.json` / `decisions.jsonl`，且满足 `data_quality.reportable=true`、
  `degraded=false`、`failed=0`、`validate decisions` exit 0；
  `data_quality.verdict=warn` 时必须在报告中列出 `reasons`，`invalid` 或旧 schema `0.1`
  摘要不得当作完整样本；缺项写 BLOCKED，不省略。

### 8.1 每轮摘要与提前停止

- 每个正式轮次单独建目录，Agent 只传 `--log <round>/decisions.jsonl`，摘要自动写到
  同目录 `agent-summary.json`；不要让多轮共用一个摘要路径。
- harness 用 `SIGTERM` 停止 Agent。Agent 处理完当前窗口后退出并照常写摘要，退出码为 `0`；
  `SIGINT`（如终端 Ctrl-C）退出码为 `130`，C 侧脚本必须显式区分，不能把 `130` 当崩溃。
- harness 计划停止的轮次启动 Agent 时不传 `--steps`，workload 结束后以 `SIGTERM`
  停止，摘要 `data_quality.requested_windows=null`，覆盖率按实际窗口数计算并须满足
  `observed_windows` / `usable_windows` 覆盖率 >= 0.80、`reportable=true`、`failed=0`、
  `degraded=false` 且 `lifecycle.json` 为 `round_status=ok`；异常早退、非零退出码、
  validate 失败或观测缺失仍判 invalid。
- 仅显式传 `--steps N` 时，提前停止的一轮即使 `reportable=true` 也不是完整样本：
  `windows < requested_windows` 时只能在报告中单列或作废，不得与跑满 `--steps N`
  的轮次合并均值。
- 停止后仍要跑 `validate decisions`；已完成的窗口记录有效，无需截断日志。
