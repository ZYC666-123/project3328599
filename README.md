# ACE — 面向 openEuler 的自适应资源管控

2026 年操作系统设计赛（中西部与华南区域赛）参赛项目。基于 sched_ext 构建事件驱动的调度 Agent：
eBPF 观测 → 负载分类与路由 → 热切换专家调度器 → 验效与回滚。官方要求代码在
openEuler 24.03-LTS-SP3 上可编译、运行、测试；项目统一使用自编 6.12.119 + scx v1.0.10
启用 sched_ext，并保留 openEuler 默认 6.6 内核的降级模式作为兼容路径。

> 提交截止 2026-12-27；官方提交需落到赛题指定托管平台，本仓库为主开发仓。

## 实验环境矩阵

| 层级 | 环境 | 能验证什么 | 数据用途 |
| --- | --- | --- | --- |
| L1 | Docker（宿主 Ubuntu 26.04 + 6.12.119，openEuler 24.03 用户态） | 功能闭环、热切换、契约测试、异常路径、openEuler 编译链兼容 | 仅趋势参考，不作主证据 |
| **L2-bare** | **openEuler 24.03-SP3 + 6.12.119 裸机（C 的数据机）** | **官方发行版上的 sched_ext 闭环、真实热切换、三基线与自适应主数据** | **主数据唯一来源** |
| L2-vm | openEuler 24.03-SP3 + 6.12.119 OVA（C 的虚机） | 联调预演、三类 workload 冒烟 | 趋势参考，不作主数据 |
| L2-stock | openEuler 24.03-SP3 原生 6.6（C 或 A） | 官方默认内核兼容、降级模式 | 兼容性证据，无 scx 性能数据 |
| L3 | 裸机 Ubuntu 26.04 + 6.12.119（B 开发机） | 跨发行版单 workload smoke | 附录，不作主结论 |

**主数据口径**：`L2-bare` 是唯一主数据；L2-vm、L2-stock、L3 仅作预演、兼容性对照或附录，
不得替代 L2-bare 主数据。目标基线为全链路 `6.12.119` + `scx v1.0.10`；官方环境为
openEuler 24.03-LTS-SP3，6.6 仅作为兼容与降级路径。P 核 cpuset 按数据机现场拓扑确认
（B 机为 `0–15`，不得复制到其他机器），governor=performance、turbo=off、cgroup v2，
详见 `docs/methodology.md`。

## 系统架构

项目采用“观测—决策—执行—验效”的事件驱动闭环，Agent、策略服务、内核调度器与评测 harness 在同一仓库内协同：

```
                 ┌──────────────────────────────────────────────┐
                 │                ACE Agent (agent/)            │
 观测 JSONL 1Hz  │  observer ──► router(规则+滞回+驻留) ──► loop │
 /var/lib/ace/   │      ▲                  │                    │
 observations    │      │                  ▼                    │
                 │  decisions.jsonl   SchedulerBackend          │
                 └───────────────────────┬──────────────────────┘
                                         │ apply/status/unload
                                 policy_service (kernel/policy_service)
                                         │
                                 /sys/kernel/sched_ext
                       scx_simple / scx_rusty / scx_lavd / scx_ace
```

- **观测层**：`kernel/observer` 通过 eBPF 采集 `sched_switch`/`sched_wakeup`、runnable latency 分位、PSI、cgroup 用量，聚合成 1 秒窗口特征向量；`agent/observer.py` 按 `docs/interface.md` schema 读取 JSONL 观测。
- **决策层**：`agent/router.py` 以规则状态机 + 阈值滞回 + 最小驻留 2.5 s 将负载分四类；内置可选的上下文 bandit（`router.learning.enabled`，默认关闭，UCB + 经验回放；`reward_mode=binary|graded`，默认二值奖励保证可复现），策略选择受 backend `/policies` 白名单约束。LLM 只做离线参数搜索与日志解释，不进在线决策链；`agent/verification.py` 负责切换后验效与回滚。
- **执行层**：`agent/backend.py` 定义 `SchedulerBackend` 抽象，提供 `MockBackend`（离线单测/演示）与 `HttpBackend`；`kernel/policy_service/` 提供真实策略服务，负责 sched_ext 调度器的 apply/status/unload、切换失败回滚与 watchdog 状态监测；`kernel/scx_ace/` 提供自研调度器。另有 `act.cgroup` 工具，可向 profile 白名单内的已有 cgroup 写 `cpu.weight` / `cpu.max`（默认关闭，不创建 cgroup、不迁移进程）。
- **评测闭环**：`eval/` 提供 `run_all.sh`、三基线执行、每轮摘要与图表生成，并与 `agent` 的 decisions / agent-summary 对接，形成可复现的数据质量门禁。
- **降级模式**：内核无 sched_ext（`E_NOT_SUPPORTED`）或 watchdog 触发 `fallback=true` 时，自动停止 scx 切换、标记 `degraded` 并记录原因；可按 profile 选择写入已有 cgroup 的 `cpu.weight` / `cpu.max`（默认关闭，Agent 不创建或迁移 cgroup）。

## 快速开始（L1，无需 sched_ext）

```bash
# 纯本地演示，只需 Python 3.11+ 与 PyYAML
python3 -m agent.cli run --profile config/profiles/l1.yaml --steps 30 --interval 0.1

# 跑契约与路由测试
python3 -m unittest discover -s tests -v

# 运行中热加载路由/验效参数（SIGHUP，不重启进程、不丢驻留状态）
python3 -m agent.cli run --profile config/profiles/l1.yaml --steps 60 --interval 0.1 &
kill -HUP <pid>

# 查看 Tool 契约 / 运行 YAML 技能
python3 -m agent.cli tools list
python3 -m agent.cli skill run handle_latency_spike --profile config/profiles/l1.yaml
python3 -m agent.cli skill run apply_cgroup_weight --profile config/profiles/l1.yaml \
  --input path=ace.slice --input cpu_weight=200   # 需先启用 resource_control

# Docker（openEuler 24.03 用户态，共享宿主 6.12.119 内核）
docker build -f docker/Dockerfile -t ace-agent:dev .
docker/run-dev.sh run --profile /ace/config/profiles/l1.yaml --steps 30 --interval 0.1

# 评测骨架（仅验证流程与数据格式，measured=false，不可作为性能结论）
bash eval/run_all.sh --profile l1 --baseline a --reps 1
```

## 项目状态

Agent L1 闭环、`policy_service`、`eval/` harness（基线 A/B/C 状态检查、adaptive 生命周期、
每轮摘要与 `validate` 门禁）已合入；V6 裸机联调 23/23 PASS、Windows 匹配归档复核返回 0，
但联调结果仅作 integration-only，不计入正式性能样本。Redis GET 波动、HTTP 直方图校准、
L2-bare 正式矩阵与报告/视频仍在推进。接口与联调节奏见 `docs/interface.md`。

## 项目里程碑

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
├── agent/            # 决策闭环、Tool/Skill、backend 抽象、CLI
├── kernel/           # eBPF 观测、自研 scx_ace、policy_service/loader
├── eval/             # 评测 harness、run_all.sh、图表脚本
├── docker/           # Dockerfile、run-dev.sh、env-check.sh
├── config/profiles/  # l1.yaml、l2.yaml、l2-degraded.yaml、l3.yaml、l3-d7.yaml（同一套代码只换 profile）
├── config/skills/    # YAML 技能编排（handle_latency_spike 等）
├── docs/             # interface.md、methodology.md、kernel-decision.md、tools.md
├── results/          # 只放 JSON 与图表，不放二进制
└── tests/            # 契约测试 + 路由/回放测试
```

## 基线定义（性能项 25 分）

- **基线 A**：`L2-bare` openEuler 24.03-SP3 + 6.12.119，sched_ext 不加载（原生 EEVDF）——主对照。
- **基线 B**：同一台 `L2-bare` 固定单个专家策略（默认 `scx_rusty`；其他策略须先扩展 D7
  allowlist 并通过真机验收）全程不切——检验自适应收益是否只来自单策略。
- **基线 C**：`L2-stock` openEuler 原生 6.6 EEVDF（若在 6.6 虚机执行须标注“VM 兼容对照”）
  ——兼容性对照，结果标记 `appendix=true`，不与 L2-bare 主数据合并。

连续型 workload 60 s 稳态 + 10 s 预热（延迟/混合），吞吐编译按批次自然完成计时；
每组 5 次取中位数与 IQR，固定 `performance` governor、关闭 turbo、按现场拓扑绑 P 核。
详见 `docs/methodology.md`。

## 分工

| 角色 | 职责 | 目录 |
| --- | --- | --- |
| A（内核/BPF） | 6.12 内核与 sched_ext 环境、自研 scx_ace、eBPF 观测、D7/6.6 降级冒烟 | `kernel/` |
| B（Agent 框架） | 决策闭环、Tool/Skill schema、路由/滞回/回滚、决策日志与回放、eval harness/validate、验收审计 | `agent/`、`tests/`、`eval/` 校验部分 |
| C（评测执行） | L2-bare 环境、三基线对照、正式采集、报告与视频 | `eval/` 执行与数据、`docs/` 报告 |

接口与联调节奏见 `docs/interface.md`。
