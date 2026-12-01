# 内核版本决策（ADR-002）

状态：已接受 · 2026-11-30 · 更新 2026-12-01（B 数据机验证）
取代：ADR-001（统一 7.0，已废弃）

## 决策

1. **全链路自定义内核统一为 Linux 6.12.119，scx 统一为 v1.0.10。**
2. **官方主环境**：openEuler 24.03-LTS-SP3 + 6.12.119（C 的 OVA 或裸机）。
3. **L3 主数据**：裸机 Ubuntu 26.04 + 6.12.119，作为官方鼓励的跨发行版验证。
4. **6.6 原生内核只作兼容选项**：openEuler 24.03-SP3 默认内核，跑降级模式，不是硬门槛。
5. **7.0 退役**：只保留 GRUB 救援启动项，不参与实验矩阵，不产出主数据。

## 背景

- 官方赛题要求：**最终代码应能在 openEuler 24.03-LTS-SP3 上正常编译、运行和测试**；
  官方同时鼓励在其他 Linux 发行版上完成兼容性验证。**官方没有指定 6.6 内核。**
- sched_ext 自 6.12 合入主线；openEuler 24.03-SP3 默认 6.6 内核不带 sched_ext。
- C 已构建并验证 openEuler 24.03-SP3 + 6.12.119 + scx v1.0.10 的 VirtualBox 环境，
  `scx_bpfland` / `scx_lavd` / `scx_rusty` 可加载，6.6 原生内核可随时回退。
- B 数据机已于 2026-12-01 安装并手动启动 `6.12.119`；GRUB 默认仍为 `7.0.0-42-generic`，
  实验时手动选择 6.12.119，7.0 保留救援。
- scx 依赖内核 BTF 与 kfunc，跨大版本不保证兼容；7.0 与 6.12 不共享 scx 二进制。

## 理由

1. **与官方发行版和 C 的环境对齐**：openEuler 24.03-SP3 + 6.12 是“官方用户态 + 最接近
   官方的 sched_ext 内核”，避免三个人各用一套环境。
2. **6.12 比 7.0 更接近 6.6**：6.12 是首个 mainline sched_ext，跨版本风险更小。
3. **只维护一套内核/一套 scx**：A 只需按 6.12 + scx v1.0.10 构建，C 的 OVA 可直接复用。
4. **官方鼓励跨发行版**：Ubuntu 6.12 作为 L3 主数据，不违背要求，反而补足兼容性证据。
5. **7.0 没有额外收益**：只带来 C 重建环境、A 重编 scx、两套数据不可比的成本。

## 环境矩阵

| 层级 | 环境 | 用途 |
| --- | --- | --- |
| L1 | Docker：宿主 Ubuntu 26.04 + 6.12.119，openEuler 24.03 用户态 | 功能、契约、趋势参考 |
| L2 | openEuler 24.03-SP3 + 6.12.119（C 的 OVA/裸机） | 官方发行版上的 sched_ext 闭环 |
| L2-stock | openEuler 24.03-SP3 + 6.6 原生默认内核 | 兼容性、降级模式 |
| L3 | 裸机 Ubuntu 26.04 + 6.12.119 | 主数据、跨发行版验证 |

## 交付方式

```
openEuler 24.03-SP3（C 的 OVA 或裸机）
├── GRUB: 自编 6.12.119       → sched_ext 正常路径、真实热切换、官方发行版演示
└── GRUB: 原生 6.6            → 默认内核兼容、E_NOT_SUPPORTED 降级路径
```

- 自编内核关键项：`CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_BPF_SYSCALL=y`、
  `CONFIG_DEBUG_INFO_BTF=y`、`CONFIG_BPF_JIT=y`、`CONFIG_PSI=y`、`CONFIG_CGROUP_BPF=y`。
- 6.6 启动项必须保留，且默认环境也要能跑 `l2-degraded`。
- OVA 不进仓库；仓库只放 6.12 内核 config/构建说明、scx 版本与验证步骤。
- B 数据机已安装 6.12.119 启动项，7.0 只保留 GRUB 救援，不参与实验；默认启动仍为 7.0，
  实验时手动选择 6.12.119。

## 验证清单

- [ ] `uname -r` 为 `6.12.119`
- [ ] `ls /sys/kernel/sched_ext` 存在，`cat /sys/kernel/sched_ext/state` 为 `disabled`
- [ ] `ls /sys/kernel/btf/vmlinux` 存在
- [ ] `bpftool feature probe kernel | grep sched_ext` 通过
- [ ] `scx_simple` 可加载、可卸载、watchdog 正常
- [ ] 6.6 启动项无 `/sys/kernel/sched_ext`，`l2-degraded` 仍能跑
- [ ] `env-fingerprint.json` 记录 6.12.119、scx 版本与 kernel config 哈希

### B 数据机验证记录（2026-12-01）

- [x] 手动启动 `6.12.119`；GRUB 默认仍为 `7.0.0-42-generic`
- [x] `/sys/kernel/sched_ext` 存在，`state=disabled`；`/sys/kernel/btf/vmlinux` 存在
- [x] `CONFIG_SCHED_CLASS_EXT`、`CONFIG_BPF_SYSCALL`、`CONFIG_BPF_JIT`、
  `CONFIG_DEBUG_INFO_BTF`、`CONFIG_PSI`、`CONFIG_CGROUP_BPF` 均为 `y`
- [x] `kernel_config_sha256=9d4b81464872481618d6df1ad7431f4627fd131132f15df6fd3e555a8d6be9ac`
- [x] B 侧 T0–T5、T7 通过；T6 因 `scx_*` 与 `/run/ace/policy.sock` 缺失阻塞
- [ ] `bpftool feature probe kernel` 需 root 复验；普通用户因权限不足不能作为失败证据

## 影响

- `kernel/` 侧 BPF 代码按 6.12 kfunc 编写，scx 基线为 v1.0.10，不再按 7.x 写。
- `agent/` 与内核版本无关；Docker L1 继续使用 openEuler 24.03 用户态。
- `eval/` 的主数据环境改为 Ubuntu 6.12.119；6.6 只做兼容性对照。
- 如果评审只提供 stock 6.6 且不允许换内核，sched_ext 闭环不可用；此时必须保证降级模式
  可运行，并在交付文档中给出 6.12 内核安装步骤。该风险写入演示与答辩说明。
