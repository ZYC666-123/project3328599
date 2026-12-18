# L2-bare 调度诊断与退出证据

单独诊断批次中固定并发、请求数、预热、服务端与客户端 CPU 集合。轮换默认、固定 Simple、固定 Rusty、自适应的执行顺序；每轮在服务启动后、压测开始前从另一个终端执行下列命令，持续时间覆盖预热和计时。每个需要观察的进程单独传 --pid，nginx 选 worker 而非仅 master。若有多实例先核对 PID。短命客户端启动后可另开一份采集。

```bash
pgrep -a -x redis-server
pgrep -a -x nginx
read -rp '本轮目标进程 PID: ' pid
out=$(mktemp -d /var/tmp/ace-diag.XXXXXXXX)
echo "$out"
python3 kernel/policy_service/cpu_placement.py --pid "$pid" --seconds 90 --output "$out/cpu.jsonl"
```

按 PID、TID、start_ticks 对齐同一线程。allowed 为允许集合；last_cpu 为 proc stat 第 39 列，表示最近运行的 CPU，休眠时可重复。结合 cpu_ticks 增量与 topology、P/E 列表看活跃时段，不能从样本占比推导精确驻留时长。migrations 为内核累计 se.nr_migrations，取同线程首尾差。scaling_khz 是对应 CPU 在采样时刻的驱动读数。缺失字段为 null，检查 missing 和 never_sampled。记录 SET、GET 各自时间边界、吞吐和延迟，单次下降待复测。采集器读 procfs/sysfs 有开销，正式性能轮另行执行。

## 静态权重与超时核查

对照 [scx v1.0.10](https://github.com/sched-ext/scx/tree/v1.0.10/scheds) 的 scheds/c/scx_simple.bpf.c、scheds/rust/scx_{rusty,lavd,bpfland}/src/bpf/main.bpf.c 和本仓 kernel/scx_ace/scx_ace.bpf.c。五个 ops 均未注册 cgroup_set_weight。评测中将 SCX 组级 cpu.weight 效果标为未验证，不能用写入或读回成功证明分配生效。若要验证须另约独占窗口，对比同核竞争的两个兄弟组在等权及交换权重后的 cpu.stat usage_usec 增量，保留默认调度对照。

| 策略 | 任务权重相关路径 | BPF ops 显式 timeout_ms |
| --- | --- | --- |
| Simple | 加权虚拟时间模式读取任务权重 | 未显式指定 |
| Rusty | set_weight 和任务负载统计 | 10000 |
| LAVD | 加权服务时间 | 30000 |
| BPFLand | 加权虚拟运行时间 | 5000 |
| ACE | FIFO 队列未见权重消费 | 未显式指定 |

这些数值来自源码声明；现场另存调度器版本、启动参数、内核和二进制哈希。保留旧 skeleton 警告原文、bpftool version、libbpf 版本和加载器 stderr，待同一构建复现。

## 服务退出归因

在本轮独立的 policy_service 日志里查找 scx_event 后的 JSON。monitor_config 记录用户态轮询周期（默认 0.5 s），与内核 runnable stall 超时分开。按 service_pid、pid、monotonic_ns 串联 spawn、registered、stop_requested 和 stop_result；reason 区分 switch、unload、shutdown，exit_before 非空表示发出停止请求前进程已退出。kill_requested 表示服务尝试升级信号。load_failed 和 rollback_result 用于恢复审计。

fallback_observed 记录首次可见的子进程退出、内核 disabled、ops 变化或 sysfs 不可读。用同一时间段的 journalctl -k、调度器退出日志和信号记录核对根因。只有内核日志明确记录 watchdog 才标记内核超时；未能确定时填未知。轮询间隔内无记录的瞬态仍可能漏检。复测结束保留实际退出码、卸载后 state、原服务和 turbo 恢复读回。原始日志留在数据机。
