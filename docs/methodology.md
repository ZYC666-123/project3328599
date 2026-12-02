# 实验方法论（Methodology）

版本：v0.1 · 2026-11-30。任何性能数字离开本文件描述的约束都不进报告。

## 1. 环境矩阵与职责

| 层级 | 环境 | Owner | 能验证 | 数据用途 |
| --- | --- | --- | --- | --- |
| L1 | Docker：宿主 Ubuntu 26.04（6.12.119），openEuler 24.03 用户态 | B（维护），A 提依赖 PR | 决策闭环、热切换、异常路径、openEuler 编译链 | 趋势参考 |
| L2 | openEuler 24.03-SP3 + 6.12.119（C 的 OVA 或裸机） | A/C | 官方发行版上的 sched_ext 闭环、真实热切换 | 官方主环境与联调证据 |
| L2-stock | openEuler 24.03-SP3 原生 6.6（默认内核，KVM/Live） | A | 官方默认内核兼容、降级模式 | 兼容性证据 |
| L3 | 裸机 Ubuntu 26.04（`6.12.119`） | B | p99、吞吐、能耗、切换正确性、跨发行版验证 | **主数据唯一来源** |

官方要求是“最终代码应能在 openEuler 24.03-LTS-SP3 上正常编译、运行和测试”，并鼓励在其他
Linux 发行版上做兼容性验证；**没有锁定 6.6 内核**。因此 6.12 是主内核，6.6 原生只是默认内核
兼容选项，不是硬门槛。

一句话：**L2 是“官方发行版上能跑”，L3 是“跨发行版跑得多好”，L2-stock 是“默认 6.6 内核不崩”。**

## 2. 硬件事实与绑核（2026-11-30 实测）

```
CPU(s): 32        Model: Intel Core i9-14900HX（8 P 核 × HT + 16 E 核）
P 核（physical core 0–7）: logical CPU 0–15，最高 5.6–5.8 GHz
E 核（physical core 8–23）: logical CPU 16–31，最高 4.1 GHz
内存: 30 GiB
```

**目标内核**：全链路 `6.12.119` + `scx v1.0.10`。B 数据机已于 2026-12-01 安装并手动启动
6.12.119；GRUB 默认仍为 `7.0.0-42-generic`，实验时开机手动选择 6.12.119，7.0 只保留救援；
CPU 拓扑不变。

**修正**：此前讨论中的 `taskset -c 0-7` 只覆盖 4 个物理 P 核（CPU 0–7 是 core 0–3 的两条超线程）。
本机实验统一使用 **P 核全集 `0-15`**，并写进所有 profile 的 `cpuset`：

```bash
taskset -c 0-15 <workload>
docker run ... --cpuset-cpus="0-15" ...
```

- 禁止把负载甩到 E 核：异构性会淹没调度器收益。
- 如需减半负载，用 `0-7`（4 个物理 P 核）作为备选，但**同一组实验内不得混用**。

## 3. 三条基线

| 基线 | 配置 | 回答的问题 |
| --- | --- | --- |
| A | Ubuntu 6.12.119 内核，sched_ext 不加载（原生 EEVDF） | 相对默认调度器提升多少（主结论） |
| B | 同一台机器固定 `scx_rusty` 或 `scx_lavd`，全程不切 | 自适应收益是否只来自某个专家策略 |
| C | openEuler 6.6 原生 EEVDF（默认内核，L2-stock 虚拟机） | 交付环境上是否退化 |

文档必须写明：“不同内核的 EEVDF 不完全可比，故主结论以基线 A 为准；6.6 只作兼容性对照。”

## 4. Workload

| 名称 | 命令骨架 | 观测指标 |
| --- | --- | --- |
| 延迟型 | `nginx` + `wrk2 -R <定速> -t8 -c64 -d60` | p50/p99/p999 延迟、超时率 |
| 吞吐型 | 大项目 `make -j16`（固定源码与编译器版本） | 总耗时、CPU 利用率 |
| 混合型 | `sysbench cpu` + `redis-benchmark` 并发 | p99、吞吐、切换事件数 |

每组负载跑 60 s 稳态，预热 10 s 丢弃，重复 5 次取中位数与 IQR；同时记录切换次数与驻留时间。

## 5. 固定变量（不固定就没有可比性）

1. **CPU governor**：`cpupower frequency-set -g performance`。
2. **Turbo**：BIOS 关闭，或 `echo 1 > /sys/devices/system/cpu/intel_pstate/no_turbo`。
3. **绑核**：workload、Agent、采集器全部限制在 `0-15`。
4. **散热**：持续满载 60 s 必降频；垫高散热、空调直吹，记录 package temperature。
5. **后台**：测试期间关闭 IDE、浏览器、容器构建等宿主负载。
6. **内核与 scx 版本**：全链路统一 6.12.119 + scx v1.0.10（见 `docs/kernel-decision.md`），
   `env-fingerprint.json` 落到每次结果目录；6.6 只用于兼容性冒烟。

## 6. 容器与虚拟机的数据边界

- 容器共享宿主内核：scx 能真实加载，`/sys/kernel/sched_ext` 挂载即可用；
  但宿主其他进程、`--cpuset-cpus` 缩减、全局调度域污染使绝对值不可信。
- 虚拟机：虚拟化开销不可忽略；C 的 6.12 OVA 用于 L2 官方发行版联调与趋势参考，
  不作为 L3 主证据；L3 主数据取 Ubuntu 6.12.119 裸机。
- 折中写法（报告可直接引用）：
  > “同一套 harness 在 L1 与 L3 各跑一遍。同一策略的相对收益差在 5% 以内且趋势一致，
  > 说明容器环境复现了裸机的相对趋势；绝对数值以 L3 裸机为准。”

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

## 8. 结果目录约定

```
results/<date>-<profile>-<workload>-<policy-or-adaptive>/
├── env-fingerprint.json    # 内核、scx、BTF、glibc、CPU 拓扑
├── raw/                    # 原始 JSON，保留全部 5 次
├── summary.json            # 中位数、IQR、切换次数
└── *.png                   # 图表
```

`results/` 只提交 JSON 与图片，不提交二进制与 qcow2。
