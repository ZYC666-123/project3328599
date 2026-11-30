# 内核版本决策（ADR-001）

状态：已接受 · 2026-11-30

## 决策

**所有环境统一使用 Linux 7.0 内核。** 数据机（Ubuntu 26.04 裸机）直接使用发行版内核；
交付机（openEuler 24.03-LTS-SP3 裸机）自编 7.0 内核，与 6.6 原生内核在 GRUB 中共存。

## 背景

- sched_ext 自 6.12 合入主线，openEuler 24.03/25.03/25.09 均为 6.6 基线，原生不带 sched_ext。
- scx 的 BPF 调度器依赖 kfunc，**内核到内核接口，跨大版本不保证兼容**。
- 数据机 Ubuntu 26.04 出厂 7.0，开箱带 sched_ext（实测 `/sys/kernel/sched_ext` 存在）。

## 理由

1. 数据机零成本：无需自编内核，L3 立即可用。
2. 消除跨版本风险：数据机与交付机内核一致，同一份 `.config`、同一套 scx 二进制、同一份调度器。
3. openEuler 24.03 用户态（glibc 2.38 左右）配 7.0 内核是安全组合：老用户态 + 新内核不破坏 ABI。
4. 答辩加分点：“我们通过统一内核版本消除了跨版本 kfunc 兼容风险。”

## 备选方案与放弃原因

| 方案 | 放弃原因 |
| --- | --- |
| 数据机也自编 6.12/6.18 | 与 7.0 数据机 kfunc 不兼容，需维护两套调度器；周期只剩 27 天 |
| 全用 openEuler 6.6 | 无 sched_ext，无法出调度器数据 |
| 仅用容器 | 容器共享宿主内核，不能证明“跑在 openEuler 系统上” |

## 交付机落地方式

```
交付机（openEuler 24.03-SP3 裸机或 KVM）
├── GRUB: openEuler 6.6 原生   → L2 合规冒烟、降级模式验证
└── GRUB: 自编 7.0 内核        → L3 性能数据、完整功能
```

- 自编内核关键项：`CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_BPF_SYSCALL=y`、
  `CONFIG_DEBUG_INFO_BTF=y`、`CONFIG_BPF_JIT=y`。
- 自编内核不覆盖 6.6，默认启动项保持 6.6，演示时手动选择。
- 若笔记本驱动（无线网卡/显卡）在 7.0 上异常：保留 6.6 做 L2，L3 回退到 Ubuntu 数据机，
  该降级路线写入文档，不算减分。

## 验证清单

- [ ] `uname -r` 为 7.0.x（两台机器一致）
- [ ] `ls /sys/kernel/sched_ext` 存在，`cat /sys/kernel/sched_ext/state` 为 `disabled`
- [ ] `ls /sys/kernel/btf/vmlinux` 存在
- [ ] `bpftool feature probe kernel | grep sched_ext` 通过
- [ ] `scx_simple` 可加载、可卸载、watchdog 正常
- [ ] `env-fingerprint.json` 记录内核版本与 scx 版本

## 影响

- `kernel/` 侧所有 BPF 代码按 7.x kfunc 编写，禁止复用 6.12 时代模板。
- 实验报告“环境”一章引用本 ADR 作为技术判断依据，不回避“为什么不用 openEuler 原生 6.6”。
