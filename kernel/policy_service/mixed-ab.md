# 仅限 L2-bare 的 mixed A/B 单轮诊断

独立入口基于 9b9cf5f 的 mixed 参数和采样器。两轮使用同一份诊断代码，不依赖现场 Git 仓库。只启动 mixed，省略 HTTP 和编译前序负载。A 为 disabled，B 由入口持有 Rusty 子进程。不要手工启动 Rusty 或另开监控。非正式数据，任何退出结果都不放行正式矩阵。

在原 openEuler 6.12.119 裸机独占窗口操作，先确认无人使用 80、6379 端口、没有现有 nginx、Redis、SCX 或其他压测任务。脚本会临时启动本地服务，使用 /dev/kmsg，临时将 no_turbo 设为 1，清理时恢复原值。不关闭或延长 watchdog。若检查被拒绝，保留错误，勿关闭系统保护。离线包复制到受信任目录后按以下步骤执行，仓库版则直接进入 kernel/policy_service。

```bash
python3 -I -S mixed_ab.py --check
```

核对输出与原机一致后，只执行一次以下命令。

```bash
python3 -I -S mixed_ab.py --run
```

必须以 root 在本机控制台执行。原机 Rusty 固定 /root/ace-scx-artifacts/v1.0.10/bin/scx_rusty。Rusty 和 redis-benchmark 校验上次归档 SHA256，其他程序使用原机安装版本并跨轮比较哈希。保持 performance 和原服务配置，记录 irqbalance、tuned、THP、observer 状态。脚本不调整 governor、THP 或系统服务。

每轮 sysbench 预热 10 秒，随后运行 60 秒，与 Redis SET、GET 各 100 万请求并发。服务端和 sysbench 为 0-15，只有 redis-benchmark 为 0-9,12-15。允许集合不代表实际运行核。对比上一批还改变了前序负载，不能据此单独判定根因。

约每 100 ms 检查新内核消息、state/ops 和子进程，采样器每 500 ms 记录线程。发现 stall、退出、状态不符、证据缺失或恢复失败即停止，不自动重试。该机制从内核报告故障后生效，无法预防饥饿。断电、系统失去响应或 SIGKILL 时无法保证清理，须人工核对状态，禁止直接重跑。

回传终端末行、退出码及 /var/tmp/ace-mixed-*.zip。series.json 标为 BLOCKED 或 DIAGNOSTIC_ONLY，始终 formal=false。A/B 目录查看 before/after.json、state.jsonl、kernel.log、samples/window.jsonl、client.log 和 client.jsonl；B 另有 scheduler.log、rusty.log 与 rusty.jsonl。若 sched_schedstats=0 不使用 wait_ms。日志可能含系统信息，仅团队内部传输。

退出后核对 sched_ext 为 disabled、无残留 scx_rusty、no_turbo 与检查前一致，服务已恢复。异常时保留目录和现场，勿按名称批量杀进程。

修订说明：清理时先等待 sampler 结束再停自有 scheduler，避免清理动作产生 disabled 尾样本。内核已自行回退时保留真实状态。无论 after 校验结果如何，清理阶段都会单独读取剩余内核消息至 EAGAIN，重复 stall 不会截断后续调用栈。持续刷屏超过 3 秒、读失败或环形缓冲区覆盖时标记 BLOCKED，检查 result.json。
