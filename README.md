# ACE — 面向 openEuler 的自适应资源管控

2026 年操作系统设计赛（中西部与华南区域赛）参赛项目。基于 sched_ext 构建事件驱动的调度 Agent：
eBPF 观测 → 负载分类与路由 → 热切换专家调度器 → 验效与回滚，并保证在官方 openEuler 24.03-LTS-SP3
（OLK-6.6，无 sched_ext）上以降级模式可编译、可运行。

> 提交截止 2026-12-27；官方提交需落到赛题指定托管平台，本仓库为主开发仓。

## 实验环境矩阵

| 层级 | 环境 | 能验证什么 | 数据用途 |
| --- | --- | --- | --- |
| L1 | Docker（宿主 Ubuntu 26.04，7.0 内核，openEuler 24.03 用户态） | 功能闭环、热切换、契约测试、异常路径、openEuler 编译链兼容 | 仅趋势参考，不作主证据 |
| L2 | openEuler 24.03-SP3 原生 6.6（KVM 或裸机 Live） | 官方环境编译运行、降级模式 | 合规证据，无 scx 性能数据 |
| L2b | openEuler + 自编 7.0 内核（可选） | 跨发行版交叉验证 | 辅助数据，需标注虚拟化开销 |
| L3 | 裸机 Ubuntu 26.04（7.0.0-42，sched_ext 原生） | 全部指标：p99、吞吐、能耗 | 主数据唯一来源 |

**已核对的本机事实（2026-11-30）**：`7.0.0-42-generic`；`/sys/kernel/sched_ext` 存在且 `state=disabled`；
`/sys/kernel/btf/vmlinux` 存在（可写 CO-RE eBPF）；`/dev/kvm` 存在；32 逻辑 CPU；30 GiB 内存；
Docker 29.1.3 + cgroup v2。CPU 拓扑：**P 核 = 0–15（8 物理核 × HT），E 核 = 16–31**，
实验统一 `taskset -c 0-15`（详见 `docs/methodology.md`）。

## 三层架构

```
                 ┌──────────────────────────────────────────────┐
                 │                  Agent (本项目)               │
 观测 JSONL 1Hz  │  observer ──► router(规则+滞回+驻留) ──► loop │
 /var/lib/ace/   │      ▲                  │                    │
 observations    │      │                  ▼                    │
                 │  decisions.jsonl   SchedulerBackend          │
                 └───────────────────────┬──────────────────────┘
                                         │ apply/status/unload
                                 policy_service (队友实现)
                                         │
                                 /sys/kernel/sched_ext
                              scx_simple / scx_rusty / scx_lavd ...
```

- **观测层**：eBPF 采集 `sched_switch`/`sched_wakeup`、runnable latency 分位、PSI、cgroup 用量，
  聚合成 1 秒窗口特征向量（`docs/interface.md` 定义 schema）。
- **决策层**：规则状态机 + 阈值滞回 + 最小驻留 2.5 s，负载分四类；
  可选进阶为上下文 bandit。LLM 只做离线参数搜索与日志解释，不进在线决策链。
- **执行层**：只依赖 `SchedulerBackend` 抽象（`agent/backend.py`），
  提供 `MockBackend`（离线单测/演示）与 `HttpBackend`（对接队友的 policy_service）。
- **降级模式**：内核无 sched_ext（`E_NOT_SUPPORTED`）或 watchdog 触发 `fallback=true` 时，
  自动退到 cgroup 管控并记录原因，保证官方环境可演示。

## 快速开始（L1，无需 sched_ext）

```bash
# 纯本地演示，只需 Python 3.11+ 与 PyYAML
python3 -m agent.cli run --profile config/profiles/l1.yaml --steps 30 --interval 0.1

# 跑契约与路由测试
python3 -m unittest discover -s tests -v

# Docker（openEuler 24.03 用户态，共享宿主 7.0 内核）
docker build -f docker/Dockerfile -t ace-agent:dev .
docker/run-dev.sh run --profile /ace/config/profiles/l1.yaml --steps 30 --interval 0.1
```

## 当前进度（2026-11-30）

Agent 侧已可运行：

- [x] `SchedulerBackend` 抽象 + `MockBackend` / `HttpBackend`，契约测试对 fake policy_service 全绿
- [x] 规则路由：阈值滞回 + 2 窗口确认 + 2.5 s 最小驻留，负载分四类
- [x] 决策日志 JSONL 与离线回放（回放可复现全部决策；配置漂移能被检出）
- [x] 降级模式：`E_NOT_SUPPORTED` / watchdog `fallback` 自动退到 cgroup 管控
- [x] `agentctl` CLI、L1/L2/L3 profiles、Docker 三件套、CI

待办：

- [ ] A：安装 scx 工具链（本机尚无 `scx_simple`/`scx_rusty`/`scx_loader`，见 `kernel/README.md`）
- [ ] A：D2 交 `policy_service` mock，D7 真实热切换；按 `docs/interface.md` 输出观测 JSONL
- [ ] C：workload harness、`run_all.sh`、A/B/C 三基线数据
- [ ] 全队：建 GitHub 仓并导入官方托管平台（本机暂无 `gh` CLI），补 `CODEOWNERS` 账号

## 关键节点（2026-11-30 更新，按统一 7.0 内核）

| 日期 | 里程碑 |
| --- | --- |
| 11/30–12/3 | Agent L1 闭环（已完成）；契约 v0.1 发 A；A 交 policy_service mock |
| 12/4–12/10 | 真实热切换 + eBPF 观测 + harness v0.1；openEuler L2 冒烟 |
| 12/11–12/18 | 自研 scx_ace、学习路由、cgroup/tc 扩展；第一轮完整性能数据 |
| 12/19–12/24 | 复测补数据、run_all.sh + 镜像固化、文档主体、第一版演示视频 |
| 12/25–12/26 | 术语与注释清理、视频成片、提交 |
| 12/27 | 提交截止 |

## 仓库结构

```
ace/
├── agent/            # 本项目：决策闭环、Tool/Skill、backend 抽象、CLI
├── kernel/           # 队友：eBPF 观测、自研 scx_ace、policy_service/loader
├── eval/             # 评测 harness、run_all.sh、图表脚本（负责人 C）
├── docker/           # Dockerfile、run-dev.sh、env-check.sh
├── config/profiles/  # l1.yaml、l3.yaml（同一套代码只换 profile）
├── docs/             # interface.md、methodology.md、kernel-decision.md
├── results/          # 只放 JSON 与图表，不放二进制
└── tests/            # 契约测试 + 路由/回放测试
```

## 基线定义（性能项 25 分）

- **基线 A**：Ubuntu 7.0 内核，sched_ext 不加载（原生 EEVDF）——主对照。
- **基线 B**：固定单一专家策略（`scx_rusty` 或 `scx_lavd`）全程不切——证明自适应收益不是单策略贡献。
- **基线 C**：openEuler 6.6 原生 EEVDF（虚拟机）——证明交付环境无退化。

每组 60 s 稳态、预热 10 s、重复 5 次取中位数与 IQR；固定 `performance` governor、绑 P 核、关 turbo。
详见 `docs/methodology.md`。

## 分工

| 角色 | 职责 | 目录 |
| --- | --- | --- |
| A（内核/BPF） | 内核与 sched_ext 环境、自研 scx_ace、eBPF 观测、L2 合规冒烟 | `kernel/` |
| B（Agent 框架） | 决策闭环、Tool/Skill schema、路由/滞回/回滚、决策日志与回放、agentctl | `agent/` |
| C（评测/交付） | workload harness、三基线对照、run_all.sh、镜像、文档与视频 | `eval/`、`docs/` |

当前状态与下一步见 `docs/interface.md` 末尾的联调节奏。
