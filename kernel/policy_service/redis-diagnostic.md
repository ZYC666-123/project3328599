# A 侧 Redis 与 D7 诊断（#32）

离线包解压后在本目录执行。仓库版先进入 kernel/policy_service。只读采样不启动或切换策略，不改绑核和权重。Linux、Python 3.8+、可读目标进程的 procfs。先在正式采集之外自检。

```bash
python3 placement_report.py --check
pgrep -a -x redis-server
```

自检仅验证本进程采样和汇总。确认目标实例后，在另一终端于独立诊断压测开始前运行，按需延长 90 秒。每轮重建目录。若客户端已启动可再传一个 --pid。

```bash
read -rp 'Redis PID: ' pid
out=$(mktemp -d /var/tmp/ace-redis.XXXXXXXX) && echo "$out" &&
python3 placement_report.py --pid "$pid" --seconds 90 --out "$out/run"
```

保留 run/cpu.jsonl 与 run/summary.json，另记对应轮次、GET/SET 起止时间、并发、吞吐及 p50。samples 核对 disabled、enabled/simple 或 enabled/rusty。基线 B 由 harness 管理，勿另起 Rusty。固定 Simple 只在独立诊断窗口对照。正式样本不混入诊断结果。

先核对 missing_samples、never_sampled 和线程允许集合。按线程身份和采样时的 state/ops 分组。相邻两次均在场且策略标签相同才计算差值，不能排除两次间短暂切换。active_last_cpu 是 CPU ticks 增长区间末端最近 CPU 的出现次数，非驻留时间。频率为对应 CPU 的采样范围，迁移只覆盖 migration_intervals，需与 intervals 对照。无频率或迁移读数留空。cgroup_before 是采样前 cgroup v2 快照，根组可以没有 cpu.weight。权重读回不能证明分配效果。P/E 对照 host.p_cpus、e_cpus 和现场拓扑，缺失不猜。全程统计含空闲，精确 GET/SET 分段需按原始时间戳复查。

## D7 日志

对已运行的服务，按实际 ACE_POLICY_LOG 路径读取。默认命令如下。新版本 collect-d7-evidence.sh 独立验收时改用该轮目录内 policy_service.log，若写失败查看 service.log。离线包不升级服务。无需为采样重启 D7。

```bash
grep -F 'scx_event ' "${ACE_POLICY_LOG:-/var/log/ace/policy_service.log}" | tail -n 40
```

按 service_pid、pid 和 monotonic_ns 核对 registered、stop_requested、stop_result、fallback_observed、rollback_result。无事件时检查服务版本、日志路径及权限。monitor_config 为用户态轮询，内核 watchdog 需同时间段 journalctl -k 佐证。固定 Rusty 由 harness 直接启停时另看 harness 日志。
