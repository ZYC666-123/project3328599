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
