# scx_ace v0.1

目标环境为 openEuler 24.03-SP3、Linux 6.12.119、scx v1.0.10。构建复用指定 tag 的 Meson BPF 工具链。默认采用共享 FIFO DSQ，slice_us 为 500–50000（默认 4000）。preempt_us 默认 0；启用后在调度 tick 检查本队列有等待任务且当前任务已消耗至少指定时间时让出 CPU，精度取决于 tick 周期。affinity=llc 按最高级统一缓存分队列，优先本地并允许跨组取任务。支持至多 1024 个 CPU 编号和 64 组缓存。

在仓库根目录执行，SCX_SRC 指向已有 v1.0.10 tag 的源码目录：

```bash
make -C kernel/scx_ace SCX_SRC="$HOME/src/scx-v1.0.10"
kernel/scx_ace/scx_ace --help
install -m 0755 kernel/scx_ace/scx_ace "$SCX_BIN_DIR/scx_ace"
sha256sum "$SCX_BIN_DIR/scx_ace"
sudo env ACE_ENABLE_SCX_ACE=1 ACE_ENABLE_REAL_SCX=1 SCX_BIN_DIR="$SCX_BIN_DIR" bash kernel/policy_service/run-scx.sh
```

在独占裸机窗口使用另一终端，普通 D7 验收已完成，并已确认当前 sched_ext 为 disabled。保留环境指纹、构建 SHA 和所有 API 输出。以下序列中每次 apply 应为 ok=true、switch_ms ≤ 3000，status.fallback=false，且内核 ops 与请求一致。

```bash
set -euo pipefail
api=(sudo curl -fsS --max-time 4 --unix-socket /run/ace/policy.sock)
"${api[@]}" http://localhost/policies
for p in scx_simple scx_ace scx_rusty scx_ace scx_simple; do
  "${api[@]}" -H 'Content-Type: application/json' -d "{\"policy\":\"$p\",\"params\":{}}" http://localhost/apply | jq -e '.ok and .switch_ms <= 3000'
  "${api[@]}" http://localhost/status | jq -e --arg p "$p" '.ops == $p and .fallback == false'
  test "$(cat /sys/kernel/sched_ext/state)" = enabled
  ops=$(cat /sys/kernel/sched_ext/root/ops)
  test "${ops#scx_}" = "${p#scx_}"
done
"${api[@]}" -H 'Content-Type: application/json' -d '{}' http://localhost/unload | jq -e '.ok'
test "$(cat /sys/kernel/sched_ext/state)" = disabled
```

若某步失败，记录现场状态，由服务所有者调用 unload 并核对 disabled。L2-bare 加载、时限、watchdog、参数化切换及三类 workload 性能均待现场验证。#17 跟踪验收结果。

### 固定时间片诊断

在仓库根目录执行 `python3 kernel/scx_ace/fixed_trial.py` 只打印计划。候选包括默认调度、Simple、Rusty 和 scx_ace 的 1、2、4、8、16 ms 时间片。每次只改时间片，保持 preempt_us=0、affinity=none。GET /policies 中 scx_ace 的 params_schema.x-ace-presets 提供具体参数。Agent 可按需使用原有 /apply 和参数对象，默认调度仍走 /unload。此改动不改变 L2 路由或启用开关。

裸机确认 #17 验收通过后，在独占服务、无其他控制器、内核初始 disabled 的条件下运行。使用有套接字访问权限的普通用户执行可信的前台负载。下面只是单线程示例，正式对照需要保持相同亲和性、工作集和计时区间。脚本不负责设置绑核或管理 cgroup。

```bash
python3 kernel/scx_ace/fixed_trial.py --trial default --output baseline-01 -- sysbench cpu --threads=1 --time=10 run
python3 kernel/scx_ace/fixed_trial.py --trial slice-4ms --output ace4-01 -- sysbench cpu --threads=1 --time=10 run
```

输出为新目录中的 trial.json 和 workload.log。脚本在工作负载前后核对服务和 sysfs，默认组不会发起切换。加载成功后，即使负载失败也尝试卸载并检查恢复。无法取得 apply 响应时所有权不明，停止后由服务所有者查状态。超时只管理直接子进程，不要使用会留下后台任务的命令。中断、回退、核验异常或没有完整成功记录的轮次不能计入性能结果。另存内核日志、版本、二进制哈希与 CPU 配置。所有试跑标记 formal=false。
