# 实验方法论（Methodology）

版本：v0.4 · 2026-12-14。任何性能数字离开本文件描述的约束都不进报告。

## 0. 本次修订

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

三条基线全部在 C 的 L2-bare 数据机上完成，保证同一硬件、同一内核用户态、同一 scx 版本。

| 基线 | 配置 | 回答的问题 |
| --- | --- | --- |
| A | openEuler 24.03 + 6.12.119，sched_ext 不加载（原生 EEVDF） | 相对默认调度器提升多少（主结论） |
| B | 同一台机器固定 `scx_rusty`（D7 只管理 simple/rusty），全程不切 | 自适应收益是否只来自某个专家策略 |
| C | openEuler 24.03 原生 6.6 EEVDF（L2-stock） | 交付默认环境是否退化（兼容性对照） |

- 基线 B 固定用 `scx_rusty`，与 D7 的真实策略目录一致；如需 `scx_lavd`，必须先在 D7 放开
  对应策略并通过真实切换验收，不能只在 mock 上比较。
- 基线 C 的 6.6 只作兼容性对照，不进入主结论；如果 6.6 只能在虚拟机里跑，必须标注
  “VM 兼容对照”，不得与 L2-bare 的绝对值直接比较。
- 文档必须写明：“不同内核的 EEVDF 不完全可比，故主结论以基线 A 为准；6.6 只作兼容性对照。”

## 4. Workload

| 名称 | 命令骨架 | 观测指标 |
| --- | --- | --- |
| 延迟型 | `nginx` + `wrk2 -R <定速> -t8 -c64 -d60` | p50/p99/p999 延迟、超时率 |
| 吞吐型 | 大项目 `make -j<N>`（固定源码、编译器版本与 N） | 总耗时、CPU 利用率 |
| 混合型 | `sysbench cpu` + `redis-benchmark` 并发 | p99、吞吐、切换事件数 |

每组负载跑 60 s 稳态，预热 10 s 丢弃，重复 5 次取中位数与 IQR；同时记录切换次数与驻留时间。
`N` 由数据机实际 P 核数确定并写入指纹，数据窗口内不得变化。

## 5. 固定变量（不固定就没有可比性）

1. **CPU governor**：`cpupower frequency-set -g performance`。
2. **Turbo**：BIOS 关闭，或 `echo 1 > /sys/devices/system/cpu/intel_pstate/no_turbo`。
3. **绑核**：workload、Agent、采集器全部限制在数据机确认的 P 核集合。
4. **散热**：持续满载 60 s 必降频；垫高散热、空调直吹，记录 package temperature。
5. **后台**：测试期间关闭 IDE、浏览器、容器构建、虚拟机等宿主负载。
6. **内存**：`SwapUsed=0`，空闲内存至少 4–6 GiB；`make -j<N>` 的 N 在 dry run 阶段固定。
7. **内核与 scx 版本**：全链路统一 6.12.119 + scx v1.0.10（见 `docs/kernel-decision.md`），
   `env-fingerprint.json` 落到每次结果目录；6.6 只用于兼容性冒烟。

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
├── env-fingerprint.json    # 内核、scx、BTF、glibc、CPU 拓扑、cpuset、VM/内存状态
├── agent-summary.json      # Agent 运行摘要 schema 0.2，含 data_quality 可信度判定
├── decisions.jsonl         # 路由/回滚/降级决策日志，validate decisions 校验
├── raw/                    # 原始 JSON，保留全部 5 次
├── summary.json            # 中位数、IQR、切换次数
└── *.png                   # 图表
```

`results/` 只提交 JSON 与图片，不提交二进制、qcow2、OVA 或原始大日志。

- **C**：执行 L2-bare / L2-vm / L2-stock 与真实验收，产出数据、图表和报告初稿。
- **A**：提供 scx/observer 构建产物与安装说明，修复 kernel/scx 问题；C 无 6.6 环境时承接 L2-stock。
- **B**：维护 L1、契约/单测与 validate 工具；审计 C 的指纹、JSONL、decisions/summary 与证据目录，
  必要时做 1 轮独立复跑。B 不重复跑完整矩阵。

验收线：`data_quality.reportable=true`、`degraded=false`、`failed=0`、
`validate decisions` exit 0、每个结果目录含
`env-fingerprint.json` / `agent-summary.json` / `decisions.jsonl` / `raw/` / `summary.json`；
`data_quality.verdict=warn` 时必须在报告中列出 `reasons`，`invalid` 或旧 schema `0.1`
摘要不得当作完整样本；缺项写 BLOCKED，不省略。

### 8.1 每轮摘要与提前停止

- 每个正式轮次单独建目录，Agent 只传 `--log <round>/decisions.jsonl`，摘要自动写到
  同目录 `agent-summary.json`；不要让多轮共用一个摘要路径。
- harness 用 `SIGTERM` 停止 Agent。Agent 处理完当前窗口后退出并照常写摘要，退出码为 `0`；
  `SIGINT`（如终端 Ctrl-C）退出码为 `130`，C 侧脚本必须显式区分，不能把 `130` 当崩溃。
- 提前停止的一轮即使 `reportable=true` 也不是完整样本：`windows < requested_windows`
  时只能在报告中单列或作废，不得与跑满 `--steps N` 的轮次合并均值。
- 停止后仍要跑 `validate decisions`；已完成的窗口记录有效，无需截断日志。
