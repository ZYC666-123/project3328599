# ACE 分核对照与业务指标联调

本包仅用于 L2-bare 诊断，formal=false。未包含 scx 二进制。解包到全新目录，以下命令都从包含 kernel 和 eval 的根目录执行。保留原始 45 个样本、独立诊断及新试跑的批次信息。每轮保存主机、内核、二进制哈希、CPU 绑定、温度、退出码与服务日志。

## 给 B 的接口

先保持 default 为 incumbent。不要把 two_pool 写入 policy_map。它是进程亲和性实验，未注册成 SCX。scx_lavd 已在后端白名单内，仍须检查真实 /policies 和加载结果，再做业务对照。scx_simple、scx_rusty、scx_lavd 的 params 均使用空对象。default 使用 POST /unload，成功后查 GET /status 和内核状态。

并行 JSONL 的 schema 为 ace.workload.v1。以批次、组别、operation、ts、window_ms 合并，ts 是结束时刻的 Unix 毫秒。原始时间戳与 Observer 使用同一台机器的实时时钟。窗口为左开右闭，毫秒取整导致的 1 ms 重叠会截短后一窗。仅 scope=window 可以作窗口分析，operation/run 只能看单次汇总。缺记录、缺字段或 null 均不可视为 0。每批单独输出，不能跨策略切换合并。压测进程达到稳态之前不据此回滚。

- redis 模式输入 mixed_ab 的 client.jsonl。按相邻进度消息接收时间加权估计 throughput_req_s。超过 500 ms 的间隔、混合操作、覆盖不足的窗口不输出。estimated=true 仅用于诊断。单次 GET 或 SET 的 p50 只在 operation 汇总行出现。样例目录中 A、B 的 baseline 是回放时额外添加的组别。
- wrk2 模式输入原始 wrk2 --latency 文本，复用仓库解析器，输出整轮吞吐及分位数。结束时间与持续时长由调用方提供。run_latency.py 的摘要不是原始直方图。
- requests 模式需要 C 侧提供完整逐请求 JSONL，按完成时间排序，例如 {"completed_ns":1797926125000000000,"operation":"HTTP","latency_us":362}。operation 也可以是 GET、SET。按同一 Observer 窗口计算完成数、每秒请求数与最近秩 p50/p99。必须确认输入未采样、未丢失，且窗口完整落在业务测量区间。普通压测汇总不能逆推出这些样本。原始请求延迟与 wrk2 校准延迟不可混用。
- 命令接受已完成的文件或连续的管道输入。普通文件读到 EOF 即结束。指标写到标准输出，尚未接入 Agent 自动回滚。B 侧需按批次与操作区分，并忽略过期数据及样本不足的分位数。

```bash
python3 kernel/observer/workload_metrics.py redis A/client.jsonl --observations observations.jsonl > A-workload.jsonl
python3 kernel/observer/workload_metrics.py requests requests.jsonl --observations observations.jsonl > windows.jsonl
python3 kernel/observer/workload_metrics.py wrk2 wrk2.log --end-ms "$END_MS" --duration-ms "$DURATION_MS" > http-run.jsonl
```

## 给 C 的真机执行顺序

先核对环境。此处按上次 L2 机器的路径和拓扑编写，若路径不符先核对实际安装目录。请勿在共享主机上切换调度器。

```bash
uname -r
cat /sys/kernel/sched_ext/state
lscpu -e=cpu,core,socket
BIN=/root/ace-scx-artifacts/v1.0.10/bin
sudo ls -l "$BIN"/scx_{simple,rusty,lavd}
sudo sha256sum "$BIN"/scx_{simple,rusty,lavd}
```

### 1. 两池诊断

独占原 L2 机器，Python 3.11+，6.12.119，0–15 CPU 可用，默认调度，不能有已有 nginx、Redis、sysbench 或调度器。保留原脚本的工具哈希校验、端口检查及恢复步骤。仅在符合条件时从可信、由管理员控制的目录运行。预检不通过时不要绕过检查。

```bash
sudo python3 kernel/policy_service/mixed_ab.py --two-pool --server-cpus 0-7 --client-cpus 8-15 --check
```

核对预检后才将 --check 换为 --run。脚本临时切换 no_turbo 并尝试恢复，结束后人工核对。已有专用 workload scope 时在该 scope 内执行并传入 --workload-cgroup /system.slice/ace-workload.scope。需要另外保存同时间段 Observer 数据，脚本不会创建 scope。两轮均为默认调度，Redis 服务端 0–7，客户端 8–15。shared 的 sysbench 在 0–15，isolated 在 8–15。客户端也可能被后台计算拖慢，因此要检查客户端供给。保留 /var/tmp 下新诊断 ZIP，检查 series.json、两组 result.json、after.json、samples/window.jsonl。建议复测时另行平衡先后顺序。单次差异不能认定为收益。

### 2. LAVD 与正常 unload

与两池实验分开进行。先完成普通 D7 验收，在独占环境中使用核对过的可执行文件。确认没有另一实例占用同一 socket。终端一按项目脚本启动服务。

```bash
sudo env ACE_ENABLE_REAL_SCX=1 SCX_BIN_DIR="$BIN" bash kernel/policy_service/run-scx.sh
```

终端二由有 socket 权限的用户检查策略目录。未发现 scx_lavd 时先由 C 侧核对相同 SCX 源码版本的构建产物，勿改名替代。首次只验证注册、短时保持及卸载。

```bash
curl -fsS --unix-socket /run/ace/policy.sock http://localhost/policies
python3 kernel/scx_ace/fixed_trial.py --trial scx_lavd --output lavd-smoke -- sleep 3
cat lavd-smoke/trial.json
cat /sys/kernel/sched_ext/state
```

需要 success=true、加载后 ops 对应 lavd、卸载成功、disabled、无残留 ops 且 fallback=false。短测通过后，按 C 的既有 nginx 负载准备同一个本地端点。相同绑核、并发和速率，分别测试以下两组，保留 workload.log 及 trial.json。示例为一次摸底，重复对照前不要据此改策略。

```bash
python3 kernel/scx_ace/fixed_trial.py --trial default --output http-default-1 -- python3 eval/workloads/run_latency.py --cpuset 0-15
python3 kernel/scx_ace/fixed_trial.py --trial scx_lavd --output http-lavd-1 -- python3 eval/workloads/run_latency.py --cpuset 0-15
```

请同步保留内核日志和服务端事件。失败、中断或响应丢失时先人工确认服务所有权和恢复状态，不自动重试。

### 3. 另两种 unload 场景

- 外部占用。在已有外部调度器且经其所有者确认的环境执行 sudo python3 kernel/policy_service/check_unload.py external。它新建不持有子进程的真实 ScxBackend 实例，要求卸载返回 E_BUSY 且内核状态和 ops 不变。不会给正在运行的服务发卸载请求。该项是后端直接验收，HTTP 拒绝行为还需独立服务测试。
- 已回退。在独占控制窗口，若真实 watchdog 事件后原服务仍运行，确认内核 disabled、ops 为空且 GET /status 的 fallback=true，执行 python3 kernel/policy_service/check_unload.py fallback。要求卸载幂等且 fallback 保留。附带同轮 watchdog 内核事件和服务日志。没有真实事件时标记待验，不制造线程饥饿，不把手动卸载或子进程退出当成 watchdog。

将命令输出、退出码和日志一起回传。外部占用与回退场景需要分别准备前置条件，不能连续无条件执行。

业务验效请按[逐窗请求和整轮编译口径](../observer/reward-metrics.md)接入。旧版进度和汇总仅用于诊断。
