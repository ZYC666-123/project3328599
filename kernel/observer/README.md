# A3：libbpf CO-RE 观测采集器

本目录提供 A 侧真实观测源，向 Agent 的 `JsonlObserver` 只读输出 1 Hz JSON Lines。实现使用 libbpf CO-RE + BTF，不使用 BCC。

## 数据来源

- eBPF `tp_btf/sched_wakeup` / `sched_wakeup_new`：记录任务进入 runnable 队列的单调时钟时间。
- eBPF `tp_btf/sched_switch`：任务首次切入 CPU 时计算 runnable latency，并通过 ring buffer 送到用户态；用户态按 1 秒窗口计算 p99。
- eBPF per-CPU counters：统计 wakeup 与 context switch 次数。
- `/proc/stat`：CPU 利用率与 `procs_running`；每个窗口内 100 ms 采样一次并取平均。
- `/proc/pressure/cpu`、`/proc/pressure/io`：读取 some avg10。
- cgroup v2 `cpu.stat`、`cpu.weight`：读取指定受管 cgroup 的窗口 `usage_us` 与 weight。

时间戳按接口契约要求，以进程启动时记录的 `CLOCK_REALTIME - CLOCK_MONOTONIC` 偏移换算；BPF 延迟测量使用 `bpf_ktime_get_ns()`。每条记录固定包含契约字段，`cgroups` 在未配置/不可读时为空数组。

## 依赖

目标机需具备：
- clang/LLVM（支持 BPF target）
- bpftool
- libbpf 开发头文件与库
- elfutils libelf、zlib、make、gcc、pkg-config
- 已启用 BTF 的内核（`/sys/kernel/btf/vmlinux`）

openEuler 包名以目标仓库为准，通常可从 `clang`、`bpftool`、`libbpf-devel`、`elfutils-libelf-devel`、`zlib-devel`、`make`、`gcc`、`pkgconf-pkg-config` 安装。

## 构建与安装

在仓库根目录：

```bash
make -C kernel/observer clean all
sudo make -C kernel/observer install
sudo systemctl daemon-reload
sudo systemctl enable --now ace-observer
```

也可以前台运行，便于保留启动错误：

```bash
sudo /usr/local/bin/ace-observer \
  --output /var/lib/ace/observations.jsonl \
  --cgroup-root /sys/fs/cgroup/system.slice/ace-workload.scope
```

若实验环境的受管 cgroup 路径不同，替换 `--cgroup-root`。找不到该 cgroup 时仍会持续输出观测记录，但 `cgroups` 为 `[]`；这不满足需要 cgroup 数据的完整验收。

## 验收

```bash
uname -r
test -r /sys/kernel/btf/vmlinux
systemctl status ace-observer --no-pager
tail -n 3 /var/lib/ace/observations.jsonl
python3 -m agent.cli validate observations /var/lib/ace/observations.jsonl
```

预期：
- 每秒新增一行，`window_ms` 通常约为 1000，记录实测窗口时长，`ts` 严格递增；
- 所有数值字段类型/范围符合 `docs/interface.md §2`；
- `runq_p99_us` 是由 wakeup 到首次 sched_switch 的样本分布计算，而非合成值；
- `cgroups` 每项含 `name`、`weight`、`usage_us`；首次、读取失败后首窗和计数回退窗口省略该项；
- 校验命令 exit code 为 0。

`make` 与 schema 单测不替代目标机 BPF attach 验收。请在 openEuler 24.03-LTS-SP3 / Linux 6.12.119 目标机保存 `uname -r`、BTF hash、服务日志和 JSONL 校验输出；不要把运行期 JSONL 或二进制提交到仓库。

## 分核补充诊断

补采按 `formal=false` 归档。以下需要 L2-bare 独占窗口。使用同一 checkout 中的 Observer 和 mixed 诊断脚本。先构建 Observer，并确认数据机已配置分核诊断依赖。

终端一在仓库根目录建立独立 scope。该 scope 包含测试启动器、受测进程及其辅助进程，Observer 在终端二运行。用现场拓扑确认两个 CPU 集合无 SMT 兄弟交叉。

```bash
make -C kernel/observer all
sudo systemd-run --scope --unit=ace-workload.scope --slice=system.slice \
  --property=AllowedCPUs=0-15 bash
cat /proc/self/cgroup
cat /sys/fs/cgroup/system.slice/ace-workload.scope/cpuset.cpus.effective
```

终端二进入同一仓库根目录并建立新文件，保持 Observer 运行。

```bash
capture=$(mktemp -d /tmp/ace-observer-diag.XXXXXX)
printf '%s\n' "$capture"
sudo kernel/observer/ace-observer --output "$capture/observations.jsonl" \
  --cgroup-root /sys/fs/cgroup/system.slice/ace-workload.scope
```

终端一先预检再执行一次，保留输出的诊断 ZIP。

```bash
cgroup=/system.slice/ace-workload.scope
python3 -IBS kernel/policy_service/mixed_ab.py --check \
  --server-cpus=0-7 --client-cpus=8-15 --workload-cgroup "$cgroup"
python3 -IBS kernel/policy_service/mixed_ab.py --run \
  --server-cpus=0-7 --client-cpus=8-15 --workload-cgroup "$cgroup"
```

结束后用 Ctrl+C 停止终端二中的 Observer。回传诊断 ZIP、终端一的 cgroup 和有效 CPU 集合、Observer 输出及以下校验结果。

```bash
sudo python3 -m agent.cli validate observations "$capture/observations.jsonl"
```

`util` 来自整机统计。`runq_samples` 为该窗口成功进入用户态统计的等待样本数，零表示窗口没有有效样本。旧记录缺少该字段表示未知。`cgroups[].usage_us` 为所标 cgroup 的窗口用量增量。回放时仅使用有效用量窗，分母使用实测 `window_ms × 1000 × effective_cpus`。本试验的 scope 用量包含启动器与辅助进程，按整个 scope 解读。

### 目标 CPU 集合与 PSI 的可用性

沿用原有字段。每个窗口的两端读取受管目录的 `cpuset.cpus.effective` 与 /proc/stat。仅当集合一致、计数单调且每个目标 CPU 有有效增量时，增加以下整组字段。缺失时请跳过这些特征。

- `cpuset_count` 是有效逻辑 CPU 数。
- `cpu_util_max`、`cpu_util_p95` 为各逻辑 CPU 忙碌率的最大值与最近秩 P95，范围 0 到 1。idle 与 iowait 计为空闲。16 个核的最近秩 P95 等于最大值。
- `busy_cpu_count` 是忙碌率至少 90% 的逻辑 CPU 数。

这些值包含同核其他任务的活动。目标任务本身的用量仍取 cgroups[].usage_us。每条记录还有 `psi_cpu_available`、`psi_io_available`，为 false 时原有对应 PSI 零值只是兼容占位。旧数据没有标志时可用性未知。Agent 的特征读取和分类规则由 B 侧另行接入。

在本目录独立测试统计逻辑可运行 `cc -std=c11 -Wall -Wextra -Werror tests/cpu_window_test.c -o /tmp/ace-cpu-test && /tmp/ace-cpu-test`。完整构建仍需 libbpf、内核 BTF 与原 Makefile 的工具链。分发 observer.c 时一并携带 cpu_window.h。


首次读取 cpu.stat 或 cpu.weight 失败时，Observer 向 stderr 输出一次含 --cgroup-root 的警告。每个窗口继续尝试读取，恢复后需要两个有效采样点计算增量。启动时 scope 可能尚未创建，验收以负载运行期间的记录为准。
