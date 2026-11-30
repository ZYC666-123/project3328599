# 实验方法论（Methodology）

版本：v0.1 · 2026-11-30。任何性能数字离开本文件描述的约束都不进报告。

## 1. 环境矩阵与职责

| 层级 | 环境 | Owner | 能验证 | 数据用途 |
| --- | --- | --- | --- | --- |
| L1 | Docker：宿主 Ubuntu 26.04（7.0），openEuler 24.03 用户态 | B（维护），A 提依赖 PR | 决策闭环、热切换、异常路径、openEuler 编译链 | 趋势参考 |
| L2 | openEuler 24.03-SP3 原生 6.6（KVM/Live，一次性冒烟 2 h） | A | 官方环境编译运行、降级模式 | 合规证据 |
| L2b | openEuler + 自编 7.0 内核（可选） | A | 跨发行版交叉验证 | 辅助数据，须标注虚拟化开销 |
| L3 | 裸机 Ubuntu 26.04（`7.0.0-42-generic`） | B | p99、吞吐、能耗、切换正确性 | **主数据唯一来源** |

一句话：**L1 是“能不能跑”，L3 是“跑得多好”，L2 是“官方环境认不认”。**

## 2. 硬件事实与绑核（2026-11-30 实测）

```
CPU(s): 32        Model: Intel Core i9-14900HX（8 P 核 × HT + 16 E 核）
P 核（physical core 0–7）: logical CPU 0–15，最高 5.6–5.8 GHz
E 核（physical core 8–23）: logical CPU 16–31，最高 4.1 GHz
内存: 30 GiB
```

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
| A | Ubuntu 7.0 内核，sched_ext 不加载（原生 EEVDF） | 相对默认调度器提升多少（主结论） |
| B | 同一台机器固定 `scx_rusty` 或 `scx_lavd`，全程不切 | 自适应收益是否只来自某个专家策略 |
| C | openEuler 6.6 原生 EEVDF（L2 虚拟机） | 交付环境上是否退化 |

文档必须写明：“不同内核的 EEVDF 不完全可比，故主结论以基线 A 为准。”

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
6. **内核与 scx 版本**：全链路统一 7.0（见 `docs/kernel-decision.md`），
   `env-fingerprint.json` 落到每次结果目录。

## 6. 容器与虚拟机的数据边界

- 容器共享宿主内核：scx 能真实加载，`/sys/kernel/sched_ext` 挂载即可用；
  但宿主其他进程、`--cpuset-cpus` 缩减、全局调度域污染使绝对值不可信。
- 虚拟机：虚拟化开销不可忽略，只做 L2 合规与 L2b 交叉验证，不作为主证据。
- 折中写法（报告可直接引用）：
  > “同一套 harness 在 L1 与 L3 各跑一遍。同一策略的相对收益差在 5% 以内且趋势一致，
  > 说明容器环境复现了裸机的相对趋势；绝对数值以 L3 裸机为准。”

## 7. 降级模式的验证

- 触发条件：`E_NOT_SUPPORTED` 或 `/status.fallback=true`。
- 动作：停止 scx 切换，退到 cgroup v2 管控（`cpu.weight`、`cpu.max`），日志写明原因。
- 验证：在 L2（openEuler 6.6）上执行 `agentctl run --profile l2-degraded`，
  确认进程不崩溃、日志含 `degraded=true`、演示可继续。此为评审环境的保命绳。

## 8. 结果目录约定

```
results/<date>-<profile>-<workload>-<policy-or-adaptive>/
├── env-fingerprint.json    # 内核、scx、BTF、glibc、CPU 拓扑
├── raw/                    # 原始 JSON，保留全部 5 次
├── summary.json            # 中位数、IQR、切换次数
└── *.png                   # 图表
```

`results/` 只提交 JSON 与图片，不提交二进制与 qcow2。
