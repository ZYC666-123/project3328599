# Tool / Skill 接口（B 侧）

标准化 Tool/Skills 接口是本项目的评分点之一。每个 Tool 用 JSON Schema 声明契约，
Skill 用 YAML 编排多个 Tool；所有调用都经过 `ToolRegistry`，这是 Agent 组件访问
backend 与 observer 的唯一通道。

## 1. 工具契约

`ToolSpec` 字段固定，`agentctl tools show <name>` 可查看完整契约：

| 字段 | 含义 |
| --- | --- |
| `name` | `<group>.<action>`，全局唯一 |
| `group` | `observe` / `policy` / `act` / `eval` |
| `description` | 给人和 LLM 看的一句话 |
| `params_schema` | 参数 JSON Schema，调用前强校验 |
| `returns_schema` | 返回值 JSON Schema，调用后强校验 |
| `side_effects` | 副作用说明；`none` 表示纯查询 |
| `cost` | 典型耗时，供上层编排避让 |
| `reversible` | 是否可回滚 |

校验器实现 JSON Schema 的一个子集：`type`、`enum`、`required`、`properties`、
`additionalProperties`、`items`、`minimum`/`maximum`、`minLength`/`maxLength`。
不引入 `jsonschema` 依赖，保证 openEuler 容器里只装 PyYAML 也能跑。

## 2. 内置工具

| group | name | 作用 | 副作用 | cost |
| --- | --- | --- | --- | --- |
| observe | `observe.window` | 取一个 1 Hz 观测窗口并写入内存历史 | 无 | ~1 window |
| policy | `policy.list` | 列出可用 scx 策略 | 无 | ~1 ms |
| policy | `policy.status` | 查询 state / ops / fallback | 无 | ~1 ms |
| policy | `policy.has` | 检查某策略是否可用 | 无 | ~1 ms |
| act | `act.apply` | 热切换策略（后端保证幂等） | 切换宿主机调度器 | 100–800 ms |
| act | `act.cgroup` | 向允许的已有 cgroup 写 `cpu.weight` / `cpu.max` | 修改 cgroup CPU 配额 | ~1 ms |
| act | `act.unload` | 卸载当前策略 | 卸载宿主机调度器 | 100–800 ms |
| eval | `eval.window_stats` | 最近 N 窗的均值/极值 | 无 | ~1 ms |
| eval | `eval.compare` | 切换前后各 N 窗的均值差 | 无 | ~1 ms |

`act.apply` / `act.unload` 不直接读写 `/sys/kernel/sched_ext`，一律走 `SchedulerBackend`；
`HttpBackend` 对接 A 侧 `policy_service`，`MockBackend` 用于离线演示与测试。

`act.cgroup` 是显式资源动作，默认关闭，边界比普通工具更窄：

- 只允许写 profile `resource_control.allowed_paths` 中的路径；
- 只写目标 cgroup 已存在的 `cpu.weight` / `cpu.max`；
- 不创建 cgroup、不迁移进程、不修改其他控制项；
- `resource_control.enabled=false` 时返回
  `{"ok": true, "applied": false, "reason": "disabled"}`，不会碰磁盘。

```yaml
resource_control:
  enabled: false            # 默认关闭
  root: /sys/fs/cgroup
  allowed_paths:
    - ace.slice
```

`act.cgroup` 返回 `ok/applied/path`，成功时带 `writes`，失败时带 `error`；
`applied=false` 表示配置关闭，不等同于动作成功执行。

## 3. Skill YAML

```yaml
name: handle_latency_spike
description: 延迟尖峰时切到 scx_lavd
stop_on_error: true          # 默认 true
steps:
  - id: observe
    tool: observe.window
  - id: has
    tool: policy.has
    args:
      policy: scx_lavd
  - id: apply
    tool: act.apply
    when: 'steps.observe.result.runq_p99_us >= 2500 and steps.has.result.available'
    args:
      policy: scx_lavd
```

- `id` 在技能内唯一；省略时自动命名为 `s1`、`s2`…
- `args` 支持 `${inputs.key}` 与 `${steps.<id>.result.<field>}` 引用；整个字符串是
  单个引用时保留原始类型。
- `when` 支持 `== != > >= < <= in`，可用 `and` / `or` 连接，不支持括号；
  字符串字面量要加双引号，例如 `"scx_lavd" in ...`，裸布尔路径也可直接用。
- 工具抛错，或返回 `{"ok": false}`，且 `stop_on_error: true` 时终止后续步骤。

当前仓库内置四个技能：`handle_latency_spike`、`handle_throughput_load`、
`apply_cgroup_weight`、`apply_cgroup_max`。cgroup 技能要求 `--input` 提供路径和值：

```bash
# 先确认 profile 的 resource_control 已启用且 allowed_paths 含 ace.slice
python3 -m agent.cli skill run apply_cgroup_weight \
  --profile config/profiles/l1.yaml \
  --input path=ace.slice --input cpu_weight=200
```

`--input` 的右侧按 JSON 解析：`cpu_weight=200` 是整数，`cpu_max="50000 100000"`
是字符串。

## 4. CLI

```bash
# 工具
python3 -m agent.cli tools list [--group act] [--json]
python3 -m agent.cli tools show act.apply

# 技能
python3 -m agent.cli skill list
python3 -m agent.cli skill show handle_latency_spike
python3 -m agent.cli skill run handle_latency_spike --profile config/profiles/l1.yaml
```

`skill run` 输出 JSON：每个步骤的 `ok` / `skipped` / `result` / `error`；
任一必选步骤失败时进程退出码为 1。

## 5. 边界

- 技能是**显式编排**，用于演示、运维与答辩回放；在线闭环仍由规则路由 `AgentLoop` 驱动。
- 新增工具只允许在 `agent/tools.py` 注册，参数/返回必须写 Schema，否则契约测试失败。
- cgroup 动作不是通用写文件接口：路径必须在显式白名单内，目标必须已存在；
  未列入 `allowed_paths` 的目标即使存在也会被拒绝。
