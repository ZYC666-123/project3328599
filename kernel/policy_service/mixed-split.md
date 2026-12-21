# Mixed A2 分核诊断

仅在原 L2-bare 独占窗口、团队确认后运行。由 C 根据实际拓扑选择两组不相交、无 SMT 兄弟关系的 CPU。检查 0–15 各核的 thread_siblings_list，核对每组包含的物理核、在线状态和进程允许集合。以下仅为示例，需经现场确认。预检和执行均须带两个参数，省略两项将使用原 v2 布局。

```bash
lscpu -e=CPU,CORE,SOCKET,ONLINE
for i in {0..15}; do echo "$i $(cat /sys/devices/system/cpu/cpu$i/topology/thread_siblings_list)"; done
S=0-7
C=8-15
python3 -I -S mixed_ab.py --check --server-cpus "$S" --client-cpus "$C"
```

预检返回 0 且团队核准后，仅执行一次。

```bash
python3 -I -S mixed_ab.py --run --server-cpus "$S" --client-cpus "$C"
echo "run_rc=$?"
```

A 默认，B 固定 Rusty。nginx、预热及 sysbench 仍为 0–15。禁止手工启停、自动重试或关闭 watchdog。仅作 formal=false 诊断，不能解冻正式矩阵。若不带分核参数，维持原版模式。记录实际提交、脚本哈希、两组 CPU 和完整 /var/tmp/ace-mixed-*.zip。审计使用同版 eval/audit_mixed_diag.py。仅对清理时的 existing scx_ops_enable_helper 每 250 ms 复查一次，最多 20 次，持续异常保留 verified=false 并阻断。成功恢复不清除已有 stall。

清理后只读复核，保留命令和输出。不能用后续快照补写上轮 after.json。

```bash
date -Is
cat /proc/sys/kernel/random/boot_id
cat /sys/kernel/sched_ext/state
cat /sys/kernel/sched_ext/root/ops
cat /sys/devices/system/cpu/intel_pstate/no_turbo
systemctl is-active ace-observer irqbalance tuned
ps -eo pid,comm,args | grep -E '[s]cx_|[n]ginx|[r]edis-server|[r]edis-benchmark|[s]ysbench' || true
```
