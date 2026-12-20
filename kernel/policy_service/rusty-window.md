# Redis / Rusty 单轮旁路诊断（formal=false）

仅用于独立诊断。等团队确认指纹修复已合入、C 同步版本后再测。A→B→B→A 各一份不同目录。保持机器、绑核、参数、服务、监控开销记录一致。只由原 harness 启停策略。本工具不启动负载、不设置 CPU、不修改内核。Linux Python 3.8+，同目录保留 cpu_placement.py。在可信目录用有权读取目标 /proc 及 Rusty 统计套接字的账户执行。先确认二进制与 harness 相同。

```bash
bin=$(command -v scx_rusty)
sha256sum "$bin"
"$bin" --help | grep -E 'monitor|stats'
"$bin" --help-stats
```

每轮在另一终端提前几秒启动下面对应的一条，然后立即运行团队原诊断。默认 240 秒，超时前应覆盖完整 Redis 窗口，可用 --seconds 调整。每轮等工具退出再进行下一轮。记录实际输出目录，B2、A2 同理。

```bash
python3 rusty_window.py a /var/tmp/ace-A1
python3 rusty_window.py b /var/tmp/ace-B1 --monitor "$bin"
```

若无 --monitor，B 去掉 --monitor "$bin" 只采 proc，记录限制。v1.0.10 已运行 Rusty 时，单独人工监控命令为 scx_rusty --monitor 1，勿与工具重复运行。不要使用 --stats 1，它还会启动调度器。监控进程也叫 scx_rusty，清理核查要等它退出。若日志为空、只有报错或窗口不全，统计不可用，不能按零计算。检查末行 attempted、monitor_rc 和 harness 自身的退出与恢复。B 监控随首次观察到 Rusty 启用而启动，离开 Rusty 后停止，最多一次；自身停止监控产生的负信号码不属于调度器。

## 交回 A 侧

每轮保留 window.jsonl、rusty.log、commit、boot_id、负载原始输出、GET/SET 各自起止时间（Unix ns）、实际 PID 和环境指纹。多实例须按 PID 区分。对齐实际业务窗口，按秒比较 GET 开始前后，第 0–5 秒与之后分开，SET 单列。没有逐秒吞吐不能定位业务降速时点。raw 留本地，不入库。

- per_cpu.busy_pct 使用 /proc/stat 前八项差值，扣除 idle 和 iowait。irq_pct 是硬中断与软中断时间占比。首样本为空。检查 CPU 11、SMT 兄弟和其他允许核。
- threads 中 pid=tid 为主线程。allowed 是允许集合，last_cpu 是最近运行核，不能证明锁核。按 pid/tid/start_ticks 取连续样本，run_pct 的分母是单核墙钟，wait_ms 为可运行排队时间差，slices 为运行次数差。schedstat 不可用或计数不更新时不推断等待。migrations 是累计值。短命线程可能漏采。
- rusty.log 首列为收到行的 Unix ns，含缓冲误差。cpu/load、mig、task_err、各域负载与不均衡、调度路径为全局或域级指标；mig 不是 Redis 独有迁移。A 无 Rusty 日志正常。
- 若 CPU 11 忙、Redis 排队增长且客户端或 sysbench 同期活跃在该核，支持局部竞争；若其他允许核同时闲置、B 重复出现集中放置，结合域负载检查放置与均衡。两者可同时成立。若等待低且 CPU 11 空闲，先排查客户端供给、阻塞和阶段切换。需要时另约同条件错核对照，不改变本组样本。

来源 [Rusty 入口](https://github.com/sched-ext/scx/blob/v1.0.10/scheds/rust/scx_rusty/src/main.rs) 和 [统计字段](https://github.com/sched-ext/scx/blob/v1.0.10/scheds/rust/scx_rusty/src/stats.rs)。
