# 联调接口契约（INTERFACE）

版本：v0.8 · 2026-12-23 · v0.1 由 Agent 侧（B）起草；v0.2 增加切换后验效回滚
（新增 `rollback` trigger 与运行摘要 `rollbacks` 字段）；v0.3 明确同策略 no-op 不计入
成功切换，并新增可选的 `noops` / `learning_updates` 摘要字段；v0.4 为 `verification`
增加可选 `score`，并支持 `learning.reward_mode=binary|graded`；v0.5 将运行摘要升为
schema `0.2`，新增 `data_quality` 数据可信度块；v0.6 明确 SIGTERM/SIGINT 优雅停止、
默认摘要路径与退出码；v0.7 观测契约新增可选 `runq_samples` 字段，`window_ms` 改为实测
窗口长度（约 1000 的正整数），并明确 `util` 为整机口径、由 B 用 `cgroups[].usage_us`
与有效 CPU 数计算 workload 利用率（缺测不得按 0 处理）；真实 scx 后端 `unload` 保留
已观察到的 fallback 与事件日志。mock 策略服务同步保留 fallback；v0.8 观测契约新增可选
可用性/落核/忙碌字段 `psi_cpu_available`、`psi_io_available`、`cpuset_count`、
`cpu_util_max`、`cpu_util_p95`、`busy_cpu_count`（PSI 缺失保留 `0.0` 兼容占位；局部 CPU
四字段整组出现或整组省略；P95 采用最近秩；忙核阈值固定 `>= 0.90`），并统一 observer
默认 `--cgroup-root` 为 `/sys/fs/cgroup/system.slice/ace-workload.scope`、首次读取失败
写 stderr 告警。
均为向后兼容增量。
本文件是 A ↔ B 之间唯一的正式约定：**B 不碰 scx 二进制、不直接读写 `/sys/kernel/sched_ext`；
A 不改 `agent/` 与 `tests/contract/`。**

## 0. 传输层

| 项 | 约定 |
| --- | --- |
| 协议 | HTTP/1.1，JSON body（UTF-8） |
| 正式地址 | Unix socket：`/run/ace/policy.sock` |
| 开发回退 | TCP：`http://127.0.0.1:8718`（仅本地调试） |
| 超时 | 客户端读超时 5 s；`apply` 内部最长阻塞 3 s，超时返回 `E_BUSY` |
| 日志 | policy_service 自身日志写 `/var/log/ace/policy_service.log`，不混入 Agent 日志 |

## 1. 执行契约

### GET /policies

返回可用策略列表。`params_schema` 为 JSON Schema（允许为空对象）。

```json
[
  {"name": "scx_simple", "version": "1.0", "switch_cost_ms": 500, "params_schema": {}},
  {"name": "scx_rusty",  "version": "1.0", "switch_cost_ms": 300, "params_schema": {}},
  {"name": "scx_lavd",   "version": "1.0", "switch_cost_ms": 400, "params_schema": {}},
  {"name": "scx_bpfland","version": "1.0", "switch_cost_ms": 350, "params_schema": {}},
  {"name": "scx_ace",    "version": "0.1", "switch_cost_ms": 450,
   "params_schema": {
     "type": "object",
     "properties": {
       "slice_us":   {"type": "integer", "minimum": 500, "maximum": 50000, "default": 4000},
       "preempt_us": {"type": "integer", "minimum": 0,   "maximum": 50000, "default": 0},
       "affinity":   {"type": "string",  "enum": ["none", "llc"], "default": "none"}
     },
     "additionalProperties": false,
     "x-ace-presets": {
       "slice-1ms":  {"slice_us": 1000,  "preempt_us": 0, "affinity": "none"},
       "slice-2ms":  {"slice_us": 2000,  "preempt_us": 0, "affinity": "none"},
       "slice-4ms":  {"slice_us": 4000,  "preempt_us": 0, "affinity": "none"},
       "slice-8ms":  {"slice_us": 8000,  "preempt_us": 0, "affinity": "none"},
       "slice-16ms": {"slice_us": 16000, "preempt_us": 0, "affinity": "none"}
     }
   }
  }
]
```

### POST /apply

请求：

```json
{"policy": "scx_rusty", "params": {}}
```

成功响应：

```json
{"ok": true, "ops": "scx_rusty", "switch_ms": 312, "state": "enabled"}
```

失败响应（HTTP 状态码仍为 200，错误在 body 中结构化返回）：

```json
{"ok": false, "error": {"code": "E_LOAD_FAIL", "message": "sched_ext attach failed: -16"}}
```

### GET /status

```json
{"state": "enabled", "ops": "scx_rusty", "uptime_ms": 12000, "fallback": false}
```

`state` ∈ `disabled | enabling | enabled | disabling`。
`fallback=true` 表示策略服务已观察到调度器异常回退。Agent 在本次运行第一次读到该标志时进入降级模式，包括新启动 Agent 的首次有效观测。降级持续到该次运行结束。

### POST /unload

```json
{"ok": true, "state": "disabled"}
```

### 策略名 `default`（回退默认调度器）

B 侧 `policy_map` 中的 `default` 值映射为 `POST /unload`，恢复 `disabled`（内核默认调度类）。
`MockBackend` 与 `HttpBackend` 均已实现该映射（非空参数返回 `E_PARAM`，切换中返回 `E_BUSY`），
并在决策日志/回放中用哨兵值 `"default"` 表示 `disabled` 状态（见 §3）。
A 侧真实 `ScxBackend` 已补 sysfs 回读（`state=disabled` 且 `ops` 为空才返回成功），并保留
已观察到的 fallback 与事件日志。2026-12-22 团队对齐：B 侧先把 `default` 作为 default-incumbent
候选写入 L2 `policy_map`（latency/mixed/idle 回 `default`），而 A 侧在 L2-bare 继续验证
「正常卸载 / watchdog 先回退 / 外部调度器占用」三类场景的运行时卸载能力。二者并行：
Agent 的 `default` 映射（`POST /unload`）与回退日志已由契约测试覆盖，真机卸载能力以 A 的
L2-bare 验收为准。

### 错误码（必须结构化，禁止返回裸字符串）

| code | 含义 | Agent 侧动作 |
| --- | --- | --- |
| `E_NOT_SUPPORTED` | 内核无 sched_ext / 无 BTF | 进入降级模式：停止 scx 切换、标记 degraded 并记录原因；可按 profile 配置写 cgroup 的 `cpu.weight` / `cpu.max`（默认关闭） |
| `E_LOAD_FAIL` | scx 加载失败 | 回滚到上一策略，记录并降级候选 |
| `E_BUSY` | 正在切换或忙 | 本窗口不重试，下个窗口再判 |
| `E_PARAM` | 策略名或参数非法 | 不重试，修正配置 |
| `E_UNKNOWN` | 未分类错误 | 按 `E_LOAD_FAIL` 处理并记日志 |

### 四条硬约定（比字段更重要）

1. **apply 幂等**：同 `policy` + 同参数（规范化 JSON 后哈希）且当前已 enabled，直接返回
   `{"ok": true, "switch_ms": 0, "state": "enabled"}`，不重复加载。否则决策循环抖动会连发切换。
2. **切换异步**：`switch_ms` 通常 100–800 ms，期间 `state` 为 `enabling/disabling`。
   Agent 采集器在这段时间**丢弃样本**（见 §4），否则 p99 被切换抖动污染。
3. **失败可回滚**：`apply` 失败后 policy_service 必须恢复切换前策略，或回到 `disabled`；
   `/status` 必须如实反映最终状态。
4. **watchdog 可观测**：scx watchdog 踢掉调度器后，`/status.fallback` 置 `true`，
   且同一服务进程内该状态保持到下一次成功加载策略。真实 scx 与 mock 后端均在
   `unload` 后保留已观察到的 fallback，真实 scx 同时保留事件日志。

### 时序

```
Agent                          policy_service                kernel
  │ GET /status                     │                          │
  │────────────────────────────────►│                          │
  │   state=enabled, fallback=false │                          │
  │◄────────────────────────────────│                          │
  │ POST /apply {scx_rusty}         │                          │
  │────────────────────────────────►│ attach/detach scx ops    │
  │                                 │─────────────────────────►│
  │                                 │   state=enabling         │
  │                                 │◄─────────────────────────│
  │        (100–800 ms)             │                          │
  │  ← 此期间 Agent 丢弃观测样本     │   state=enabled          │
  │◄────────────────────────────────│                          │
  │ {ok:true, switch_ms:312}        │                          │
```

## 2. 观测契约

A 侧 eBPF 采集器输出 **1 Hz JSON Lines**，默认落盘 `/var/lib/ace/observations.jsonl`，
Agent 以只读方式 tail。字段名一次定死，语义变更必须升版本号。

```json
{"ts": 1796000000123, "window_ms": 1000, "util": 0.72, "nr_running": 3.1,
 "runq_p99_us": 820, "runq_samples": 240, "wakeup_rate": 1200, "ctx_switch_rate": 9800,
 "psi_cpu_some": 0.34, "psi_io_some": 0.05,
 "psi_cpu_available": true, "psi_io_available": false,
 "cpuset_count": 16, "cpu_util_max": 0.94, "cpu_util_p95": 0.83, "busy_cpu_count": 3,
 "cgroups": [{"name": "web", "weight": 100, "usage_us": 740000}]}
```

| 字段 | 类型 | 语义 |
| --- | --- | --- |
| `ts` | int | 窗口结束时刻，epoch 毫秒（同一台机器用 `CLOCK_MONOTONIC` 换算，见 §4） |
| `window_ms` | int | 实测聚合窗口长度（毫秒），正整数，约 1000；读取/调度开销可能使其略大于 1000 |
| `util` | float [0,1] | 窗口内 **整机** CPU 利用率（`/proc/stat` 首个聚合 `cpu` 行，全部逻辑 CPU） |
| `nr_running` | float | 平均可运行任务数 |
| `runq_p99_us` | float | runnable latency（唤醒到首次运行）p99，微秒；1–99 个有效样本时 p99 等于最大值 |
| `runq_samples` | int | 可选：窗口内 runq 有效样本数，用于判断 p99 低置信窗口；`0` = 本窗口未采到有效样本（此时 `runq_p99_us=0`）；缺失/`null`=未知，**不得视为 0** |
| `wakeup_rate` | float | 每秒唤醒次数 |
| `ctx_switch_rate` | float | 每秒上下文切换次数 |
| `psi_cpu_some` | float [0,1] | `/proc/pressure/cpu` 的 some avg10 |
| `psi_io_some` | float [0,1] | `/proc/pressure/io` 的 some avg10 |
| `cgroups` | array | 受管 cgroup 的 `cpu.weight` 与 `usage_us` |
| `psi_cpu_available` / `psi_io_available` | bool | 可选：对应 PSI 读数是否有效；`false` 时 `psi_cpu_some`/`psi_io_some` 必须为 `0.0`（仅兼容占位，不表示真实压力）；缺失表示可用性未知（旧日志） |
| `cpuset_count` | int ≥1 | 可选：目标 cpuset 有效逻辑 CPU 数（与以下三项整组出现或整组省略） |
| `cpu_util_max` | float [0,1] | 目标 cpuset 内各逻辑 CPU 忙碌率最大值；idle 与 iowait 计为空闲 |
| `cpu_util_p95` | float [0,1] | 各逻辑 CPU 忙碌率的最近秩（nearest-rank）P95，恒 `<= cpu_util_max`；16 核时等于最大值 |
| `busy_cpu_count` | int [0, cpuset_count] | 忙碌率 `>= 0.90` 的目标逻辑 CPU 数；阈值固定 0.90，不做配置 |

v0.8 可选字段约定：`cpuset_count`、`cpu_util_max`、`cpu_util_p95`、`busy_cpu_count`
四字段同窗口整组出现或整组省略；仅当窗口两端 `cpuset.cpus.effective` 一致、计数单调且
每个目标 CPU 都有有效增量时才输出，缺失时跳过这些特征，不得按 0 推断。上述 CPU 占用率
包含同核其他任务的活动，workload 自身用量仍取 `cgroups[].usage_us`。Agent 的特征读取与
分类规则另行接入；无新字段的旧日志仍按旧口径校验与回放。

### 2.1 workload 利用率（cpuset/cgroup 口径）

`util` 保持整机口径不动；workload 利用率由 B 侧用 `cgroups[].usage_us` 与有效 CPU 数
计算：`workload_util = usage_us / (window_ms * 1000 * effective_cpus)`，`effective_cpus`
为该 workload 实际绑定的 CPU 数（来自 env-fingerprint 的 cpuset）。**缺测（`cgroups` 为空或
`usage_us` 缺失）不得按 0 处理**：该窗口标记为缺测，规则侧跳过或降级，不参与分类，
待 A 补齐 workload cgroup 归属后以补采数据验证。旧日志（无 `cgroups`/`runq_samples`）
仍可按旧口径回放。

采集契约：数据机必须建立名为 `workload_scope.cgroup_name`（默认 `ace-workload.scope`）的
cgroup 并让 workload 运行在其内（例如 `systemd-run --scope --unit=ace-workload.scope
--slice=system.slice ...`），observer 的 `--cgroup-root` 默认值为
`/sys/fs/cgroup/system.slice/ace-workload.scope`（basename 必须与 `workload_scope.cgroup_name`
一致），首次读取失败会向 stderr 告警。缺 cgroup 时 observer 输出 `cgroups: []`，agent 记
`scope_missing_windows` 并在首个缺测窗口告警。
校验门禁：`python -m agent.cli validate observations <path> --require-cgroups
--cgroup-name ace-workload.scope`（不带参数时保持旧行为）；决策日志的 `features` 保留
`cgroups`，供回放按本口径复算。

## 3. 决策日志（B 侧产出，C 侧只读消费）

`results/decisions.jsonl`，每次实际切换或状态变化写一行：

```json
{"ts": 1796000005123, "trigger": "router",
 "load_class_from": "latency", "load_class_to": "throughput",
 "policy_from": "scx_lavd", "policy_to": "scx_rusty", "reason": "util=0.91 nr_running=6.3",
 "confidence": 0.87, "confirm_windows": 2, "dwell_ms": 3200,
 "apply": {"ok": true, "noop": false, "switch_ms": 312}, "fallback": false,
 "degraded": false, "features": {"ts": 1796000005123, "window_ms": 1000,
 "util": 0.91, "nr_running": 6.3, "runq_p99_us": 700,
 "wakeup_rate": 1400, "ctx_switch_rate": 10500, "psi_cpu_some": 0.61, "psi_io_some": 0.04}}
```

`trigger` ∈ `router | fallback | degraded | manual | rollback`。回放只依赖本文件 + 路由配置，
不需要内核与观测数据，因此答辩时可离线重演每一次决策。回放同时比较 `policy_to` 和
`load_class_to`：前者证明策略选择可复现，后者证明负载分类可复现。`agentctl replay --compare class`
只按分类结果决定退出码，适合 `policy_source=learning` 的日志；学习策略选择仍受 bandit
状态影响，策略回放需固定学习状态文件。`rollback` 只由切换后的性能验效产生，回放时跳过
（它不是路由配置重演的结果）。

`apply.noop=true` 表示目标策略已经是当前策略，backend 幂等返回成功但**没有发生切换**；
这类记录仍会写入决策日志，但只计入 `decisions` 和 `noops`，不计入 `applied`。

Agent 启动后尚未确认 backend 已运行策略时，会按正常 `confirm_windows` 先产生一条
初始化 `trigger=router` 决策；因此首条记录可能出现 `load_class_from == load_class_to`
（例如首窗稳定分类为 `mixed`，而 Router 初始类同为 `mixed`），`policy_from` 为
`"default"` 或当前仍在运行的策略（历史日志中 `disabled` 可能记为 `null`，回放仍兼容）。
若目标策略已在运行则记 `apply.noop=true`，否则执行真实 apply/unload；回放对首末类相同的记录
按初始化决策处理。
`policy_source=learning` 的记录由可选上下文 bandit 选出；默认 `learning.enabled=false`，
此时仍按 `policy_map` 规则选择。学习记录用 `--compare class` 可确定性校验分类，策略差异
单独列在回放结果的 `mismatches` 中。

`trigger=rollback` 记录切换后验效失败并恢复上一策略；切换前是 `disabled/EEVDF` 时
`policy_to` 记为 `"default"`（恢复动作是 `POST /unload`，历史日志中的 `null` 仍兼容）：

```json
{"ts": 1796000009123, "trigger": "rollback",
 "load_class_from": "latency", "load_class_to": "mixed",
 "policy_from": "scx_lavd", "policy_to": "scx_simple",
 "reason": "runq_p99_us regressed: baseline=3000 observed=5000 threshold=3450",
 "confidence": null, "confirm_windows": null, "dwell_ms": null,
 "apply": {"ok": true, "switch_ms": 120, "error": null},
 "fallback": false, "degraded": false,
 "verification": {"ok": false, "reason": "runq_p99_us regressed",
   "score": -1.0,
   "checks": [{"metric": "runq_p99_us", "baseline": 3000,
     "observed": 5000, "threshold": 3450,
     "improvement_pct": -66.667, "ok": false}]},
 "features": {"ts": 1796000009123, "window_ms": 1000, "util": 0.55,
 "nr_running": 2.4, "runq_p99_us": 5000, "wakeup_rate": 1100,
 "ctx_switch_rate": 9000, "psi_cpu_some": 0.22, "psi_io_some": 0.03}}
```

`verification.score` 是 v0.4 可选字段，范围 `[-1, 1]`：按
`max_regression_pct` 归一化，取所有检查项中最差的 improvement。`+1` 表示达到或超过
阈值幅度的改善，`0` 表示持平，`-1` 表示达到阈值幅度的退化。`checks[].improvement_pct`
是同一归一化前的百分比，便于报告解释。旧日志缺这两个字段仍可通过校验。

B 侧 `verification` 配置口径（v0.7 增补，不改变 wire 协议）：

- `IDLE` 目标也纳入验效，只检查 `runq_p99_us`；`LATENCY` 同理；`THROUGHPUT` 只检查
  `util`（编译批次的 runq 随阶段波动大，不作为切换退化依据）；`MIXED` 同时检查两者。
- `runq_floor_us` 是低 runq 阶段的绝对噪声下限（默认 2500，与 `latency_enter_us` 对齐）：
  `runq` 阈值取 `baseline*(1+max_regression_pct/100)` 与下限的较大值；基线与观测均低于
  下限时 improvement 记为 0，不奖励噪声。
- 验效失败回滚后，该 `policy` 在 `retry_cooldown_ms`（默认 30000；L2 单轮配置用 60000）
  内不再尝试（跨负载类同样生效），避免同一方案反复切换-回滚造成抖动；配置热加载会清空
  该冷却状态。
- `min_improvement_pct > 0` 时，除不劣化外还要求最差指标至少有该比例改善，否则判定
  `verification.ok=false`，`reason` 以 `no measurable improvement` 开头并触发回滚；
  默认 0 保持旧口径（只需不超过 `max_regression_pct` 的退化）。

`learning.reward_mode` 默认 `binary`（通过 +1 / 失败 -1，保持旧行为可复现）；
设为 `graded` 时，验效通过/失败都用 `verification.score` 作为奖励，apply 失败仍为 -1。
目标策略已在运行（noop）时也记一条反馈：`binary` 记 +1（停留无劣化视为可接受）、
`graded` 记 0（无实测分数），使 bandit 能学习 incumbent 的好坏而不致退化成固定规则。
该配置只在 B 侧生效，不改变 A 的 wire 协议。

`trigger=fallback|degraded` 的记录额外带降级执行结果：

```json
{"trigger": "degraded", "degradation": {
  "ok": true, "applied": true, "path": "/sys/fs/cgroup/ace.slice",
  "writes": {"cpu.weight": "100", "cpu.max": "50000 100000"}}}
```

`degradation.enabled=false` 时返回 `{"ok": true, "applied": false, "reason": "disabled"}`；
配置非法或目标 cgroup 不存在时保留 `ok=false` 与 `error`，不中断 Agent 主循环。

## 4. 联调对齐（写进文档就是“可验证性”证据）

1. **时间基准统一**：同一台机器上，观测 `ts` 与决策 `ts` 都用 `CLOCK_MONOTONIC` 换算的
   epoch 毫秒（进程启动时记录 `time.time_ns()` 与 `clock_gettime(CLOCK_MONOTONIC)` 的差值）。
   跨机器对齐一定会错几十毫秒，正好落在 p99 尺度上，禁止。
2. **字段对得上**：`decisions.jsonl` 的 `policy_to`、`apply.switch_ms` 必须能与
   `/status` 的 `ops`、`state`、`fallback` 一一对应，否则无法证明
   “p99 变好是因为切到了 scx_rusty，而不是切换前 300 ms 的抖动”。
3. **切换窗口样本丢弃**：Agent 在 `enabling/disabling` 期间不消费观测样本；
   A 侧无需特殊处理，但**不得**在切换窗口内做性能统计。切换后验效另丢弃
   `verification.warmup_windows` 个窗口，再用 `sample_windows` 个稳定窗口的中位数比较。

## 5. 版本与变更流程

- 本契约 `v0.1`：2026-11-30 由 B 起草，A 在 24 h 内确认或改。
- `v0.2`：2026-12-10 增加 `rollback` trigger、`verification` 字段和摘要 `rollbacks`；
  都是增量字段，A 的 policy_service 无需改动。
- `v0.3`：2026-12-14 增加 `apply.noop`、摘要 `noops` / `learning_updates`，并明确
  `applied` 只统计真实切换；A 的 wire 协议无需改动。
- `v0.4`：2026-12-14 增加可选 `verification.score` / `checks[].improvement_pct` 和
  `learning.reward_mode`；只影响 B 侧决策日志与学习奖励，A 的 wire 协议无需改动。
- `v0.5`：2026-12-14 运行摘要升为 schema `0.2`，新增 `data_quality` 与观测源诊断；
  旧 schema `0.1` 字段全部保留，A 的 wire 协议无需改动。
- `v0.6`：2026-12-14 明确 `SIGTERM` / `SIGINT` 在窗口边界优雅停止、`--log` 时默认
  同目录写 `agent-summary.json`，并固定退出码语义；不新增摘要字段，A 无需改动。
- 每周最多冻结一次版本号（v0.2、v0.3…），变更走 PR，向后兼容一个版本。
- 任一方改字段必须同步改 `tests/contract/`；契约测试不绿，A 的 loader 不算“做完”。

## 6. 契约测试（门禁）

`tests/contract/test_backend.py` 是同一套用例，两个后端都能跑：

```bash
# Mock（默认，离线，CI 用）
python3 -m unittest tests.contract.test_backend -v

# 真实 policy_service
ACE_POLICY_SOCK=/run/ace/policy.sock python3 -m unittest tests.contract.test_backend -v
```

覆盖：策略列表结构、apply 成功、apply 幂等、非法参数、unload、status 字段、
切换期间状态（`enabling` + 并发 `E_BUSY`）、fallback 透传以及 成功 apply 清除 / unload 保留、
`E_NOT_SUPPORTED` 与 `E_LOAD_FAIL` 失败回滚。切换、fallback 与错误码用例会自动以
临时 socket 启动 `kernel/policy_service/server.py`（`--switch-ms` / `--fallback-on-start`
/ `--unsupported` / `--fail-policy`），无需预先手动起服务；设置 `ACE_POLICY_SOCK` 时，
同一套基础用例会额外跑在外部服务上。

### 6.1 数据格式门禁（A/C 用）

A 的采集器落盘后、C 的评测脚本消费前，先用 B 侧校验器检查 JSONL：

```bash
# 观测流：字段、类型、范围、window_ms 为正整数、ts 严格递增
python3 -m agent.cli validate observations /var/lib/ace/observations.jsonl

# 决策日志：字段、trigger 分支、apply/degradation 结构、features 完整性
python3 -m agent.cli validate decisions results/decisions.jsonl
```

退出码 `0` 表示通过，`1` 表示格式错误，`2` 表示文件/参数错误。加 `--json` 输出
`{kind, path, records, errors, truncated}`，便于 C 侧脚本直接消费；错误只报行号和
原因，不修改输入文件。v0.3 的 `apply.noop`、`policy_source`、`learning_context`
以及降级结果的 `path` / `writes` 也纳入类型校验；v0.4 的 `verification.score`
额外校验为 `[-1, 1]` 数值；v0.8 的 `psi_cpu_available` / `psi_io_available` 校验为
bool（`false` 时对应 PSI 值必须为 `0.0`）、局部 CPU 四字段整组出现或省略、
`cpu_util_p95 <= cpu_util_max`、`busy_cpu_count <= cpuset_count`；旧版记录缺少这些
可选字段仍可通过。

### 6.2 自适应运行摘要（C 用）

手动固定窗口运行（显式 `--steps`）示例；harness 每轮不传 `--steps`，由 workload 结束后的
`SIGTERM` 计划停止，此时摘要 `requested_windows` 为 `null`。进程退出后先读摘要，
再校验决策日志：

```bash
python3 -m agent.cli run \
  --profile config/profiles/l2.yaml \
  --steps 70 --interval 1 \
  --log results/run-01/decisions.jsonl \
  --summary-json results/run-01/agent-summary.json \
  --quiet
python3 -m agent.cli validate decisions results/run-01/decisions.jsonl
```

示例使用 D7-safe 的 `config/profiles/l2.yaml`；harness 只传 `--log`，摘要默认写到同目录（显式 `--summary-json` 优先）。`config/profiles/l3.yaml` 仅在 A 扩展 D7 allowlist
并完成真机验收后用于附录/跨发行版，不得用于当前真机主流程。

`agent-summary.json` 是 B 侧唯一承诺给评测消费的机器可读运行摘要：

```json
{"schema_version": "0.2", "profile": "config/profiles/l2.yaml",
 "backend": "unix", "observer": "jsonl",
 "decisions_log": "results/run-01/decisions.jsonl",
 "started_ts": 1796000000123, "finished_ts": 1796000070123, "duration_ms": 70000,
 "windows": 70, "decisions": 8, "applied": 8, "failed": 0,
 "rollbacks": 0, "noops": 0, "learning_updates": 0, "degraded": false,
 "data_quality": {
   "verdict": "warn", "reportable": true,
   "reasons": ["1 invalid observation records"],
   "requested_windows": 70, "attempted_windows": 70,
   "observed_windows": 70, "usable_windows": 68,
   "coverage_ratio": 1.0, "usable_ratio": 0.9714,
   "empty_windows": 0, "observation_errors": 0, "status_errors": 0,
   "switching_windows": 2, "degraded_windows": 0,
   "first_ts": 1796000001000, "last_ts": 1796000069000,
   "observation_span_ms": 68000, "timestamp_coverage_ratio": 1.0,
   "ts_regressions": 0, "duplicate_ts": 0, "ts_gaps": 0, "max_gap_ms": 0,
   "source": {"kind": "jsonl", "missing_polls": 0, "read_errors": 0,
              "rotations": 0, "truncations": 0, "backlog_reads_limited": 0,
              "oversized_partials_dropped": 0,
              "invalid_records": 1, "skipped_records": 0}
 }}
```

- `started_ts` / `finished_ts`：真实时间 epoch 毫秒，用于和 workload 时间轴对齐；
- `duration_ms`：Agent 进程内单调时钟耗时，不受系统时间调整影响；
- `windows`：循环尝试次数，包含空读/读失败/切换丢弃窗口；`--steps N` 且未被信号
  提前停止时恒为 `N`；提前停止时可能小于 `N`，以 `data_quality.reportable` 和实际
  窗口数判断是否完整；
- `decisions` / `applied` / `failed`：路由决策数、成功**实际切换**数、失败数；
  同策略幂等 apply 不计入 `applied`，只计入 `noops`；
- `rollbacks`：切换后验效失败并自动恢复上一策略的次数；大于 0 时需在报告中说明，
  但不单独判本轮无效；
- `noops`：目标策略已经生效、backend 幂等返回成功的次数；默认 `0`；
- `learning_updates`：学习路由写入 bandit 的奖励次数；`learning.enabled=false` 时为 `0`；
- `degraded`：本次运行是否进入降级模式（含 watchdog fallback 或内核不支持）；
- `backend` / `observer`：profile 中的配置类型；有 `--backend` 覆盖时记录覆盖值。

`data_quality` 的窗口口径：

- `requested_windows`：`--steps` 请求值；未传时为 `null`；
- `attempted_windows`：循环实际尝试次数，与顶层 `windows` 相同；
- `observed_windows`：成功从观测源拿到观测的窗口数；
- `usable_windows`：`observed_windows - switching_windows - degraded_windows`，
  即没有被启用/关闭切换窗口或降级模式丢弃的可用窗口；
- `coverage_ratio` / `usable_ratio`：分别用 `observed` / `usable` 除以 `requested`
  （未传 `--steps` 时除以 `attempted`）；分母为 0 时为 `null`；
- `timestamp_coverage_ratio`：按首末观测时间与 `window_ms` 推算应有窗口数，
  再用实际观测数相除并截断到 `1.0`，用于发现“轮询次数够但时间轴中间缺数据”；
- `first_ts` / `last_ts` / `observation_span_ms`：观测时间戳范围，不是进程起止时间；
- `empty_windows`：观测源无新数据的窗口数；
- `observation_errors` / `status_errors`：观测读取异常、backend `status()` 异常次数；
- `switching_windows` / `degraded_windows`：因 `enabling/disabling` 或降级态被丢弃的
  观测窗口数；
- `ts_regressions` / `duplicate_ts` / `ts_gaps` / `max_gap_ms`：时间戳倒退、重复、
  超过 `1.5 × window_ms` 的间隔及最大间隔。

`source` 是观测源自身的诊断；`SimulatedObserver` 时为 `null`。JSONL 字段含义：

- `missing_polls`：文件不存在的轮询次数；
- `read_errors`：`OSError` 等读取异常次数；
- `rotations` / `truncations`：检测到文件 inode 变化、长度回退的次数（信息项）；
- `backlog_reads_limited`：积压超过 `MAX_READ_BYTES`、只读尾部而跳过更早数据的次数；
- `oversized_partials_dropped`：无换行超长残片被丢弃次数；
- `invalid_records`：为寻找最新合法行而检查到的坏记录数；
- `skipped_records`：同一读取区段内因“只返回最新行”而未消费的历史记录数。

判定规则（B 侧固定实现，C 侧直接消费，不自行改阈值）：

- `invalid`：`observed_windows=0`，或 `usable_windows=0`，或
  `coverage_ratio` / `usable_ratio` / `timestamp_coverage_ratio` 任一 `< 0.80`；
- `warn`：未达到 `invalid`，但存在任一 `< 0.95` 的覆盖率，或空读、观测/状态异常、
  时间戳倒退/重复/缺口、坏记录、积压跳过、观察源读取异常、源文件缺失、
  读取被大小限制、超长残片被丢弃；
- `ok`：以上都不满足；
- `reportable`：`verdict != "invalid"` 且 `degraded=false` 且 `failed=0`。
  `warn` 仍可入报告，但必须在报告中列出 `reasons`；`invalid` 不得入报告。

C 侧判断运行是否可入报告：`data_quality.reportable=true`，同时决策日志
`validate decisions` 退出码为 `0`。schema `0.1` 的旧摘要没有 `data_quality`，
不得按新规则判定为完整；需要补跑或人工核对，不能静默当作合格样本。

### 6.3 优雅停止与每轮摘要路径（C 用）

harness 每轮固定目录布局，摘要与决策日志始终同目录同名：

```text
results/run-rep-<N>-<workload>/decisions.jsonl
results/run-rep-<N>-<workload>/agent-summary.json
```

`run-01/` 仍是兼容的旧布局（汇总侧按 `run-*` 扫描）；每个 workload×rep 独立启停
Agent，harness 启动 Agent 时不传 `--steps`，workload 结束后以 `SIGTERM` 计划停止。
目录内另有 `lifecycle.json` 记录 Agent 在 workload 结束时是否存活、退出码
（0/130/其他）、`validate decisions` 退出码和摘要门禁检查：计划停止要求
`data_quality.requested_windows == null`，覆盖率以实际 `windows` 为分母，
`observed_windows` / `usable_windows` 为正且覆盖率不低于 0.80，且
`reportable=true`、`failed=0`、`degraded=false`。异常早退（存活检查失败、非零退出码）、
validate 失败、观测缺失或摘要仍带 `--steps` 预算（`requested_windows != null`）均判
invalid，不得进入均值。

`--summary-json` 可省略：只要传了 `--log`，Agent 就默认写
`<log 同目录>/agent-summary.json`。显式 `--summary-json` 优先。因此建议 C 每轮只
传 `--log results/run-XX/decisions.jsonl`，不要再手拼摘要路径。

停止语义：

- 收到 `SIGTERM` / `SIGINT` 后不立即杀进程，而是等当前 1 s 窗口处理完，
  在下一个窗口边界退出，并照常写摘要与决策日志；
- 摘要不记录停止信号；harness 计划停止的轮次 `requested_windows` 为 `null`，覆盖率按
  实际尝试窗口数 `attempted_windows` 计算。仅显式传 `--steps N` 时，用
  `windows < requested_windows`（或 `data_quality.requested_windows` > 实际
  `windows`）识别提前停止；
- 显式 `--steps N` 提前停止的一轮**不是完整样本**：即使 `reportable=true`，也不得与
  跑满 `--steps N` 的轮次合并统计，需在报告中单列；harness 计划停止（无
  `--steps`，摘要 `requested_windows=null`）按实际窗口覆盖率与 lifecycle 门禁验收；
- 退出码：`SIGTERM` 优雅停止返回 `0`；`SIGINT` 返回 `130`；正常跑完或
  `request_stop()` 返回 `0`。harness `wait` 时对 `130` 要单独处理，不能当作崩溃；
- 信号到达前已经完成的窗口仍然有效，决策日志不需要截断。

## 7. 联调节奏

| 天 | 交付 | 门禁 |
| --- | --- | --- |
| D1 | 本文档 v0.1 发 A | A 24 h 内确认 |
| D2 | A 交付 policy_service **mock**（sleep 300 ms 返回 ok） | B 当天跑通完整闭环 |
| D4 | A 交付环境契约（Dockerfile + run-dev.sh + env-check.sh） | `agentctl run --profile l1` 在容器内跑通 |
| D7 | 真实 `apply(scx_simple)` 上线 | 契约测试对真实后端全绿 |

每 3 天一次 30 分钟联调，固定议题：接口是否变更、错误码是否够用、数据字段是否缺。
