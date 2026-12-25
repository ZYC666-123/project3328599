/* SPDX-License-Identifier: Apache-2.0 */
#include <scx/common.bpf.h>

char LICENSE[] SEC("license") = "GPL";
UEI_DEFINE(uei);

/* Queue zero is shared and also handles CPUs outside the discovered topology. */
enum { ACE_CPU_SLOTS = 1024 };
const volatile u32 cpu_queue[ACE_CPU_SLOTS];
const volatile u32 nr_groups;
const volatile u64 slice_ns = 4000000;
const volatile u64 preempt_ns;

static __always_inline u32 queue_for(s32 cpu)
{
    u32 idx = (u32)cpu;

    _Static_assert((ACE_CPU_SLOTS & (ACE_CPU_SLOTS - 1)) == 0, "power of two required");
    if (idx >= ACE_CPU_SLOTS)
        return 0;

    /* Clang 17 may test a copy of idx. Keep an explicit bound on the
     * register used for addressing, after rejecting invalid CPU IDs. */
    barrier_var(idx);
    return cpu_queue[idx & (ACE_CPU_SLOTS - 1)];
}

void BPF_STRUCT_OPS(ace_enqueue, struct task_struct *p, u64 flags)
{
    scx_bpf_dsq_insert(p, queue_for(scx_bpf_task_cpu(p)), slice_ns, flags);
}

void BPF_STRUCT_OPS(ace_dispatch, s32 cpu, struct task_struct *prev)
{
    u32 home = queue_for(cpu);
    if (scx_bpf_dsq_move_to_local(home))
        return;
    /* Allow stealing so affinity changes cannot strand a runnable task. */
    for (u32 q = 0; q <= 64; q++) {
        if (q > nr_groups)
            break;
        if (q != home && scx_bpf_dsq_move_to_local(q))
            return;
    }
}

void BPF_STRUCT_OPS(ace_tick, struct task_struct *p)
{
    if (preempt_ns && p->scx.slice <= slice_ns - preempt_ns &&
        scx_bpf_dsq_nr_queued(queue_for(scx_bpf_task_cpu(p))) > 0)
        p->scx.slice = 0;
}

s32 BPF_STRUCT_OPS_SLEEPABLE(ace_init)
{
    for (u32 q = 0; q <= 64; q++) {
        if (q > nr_groups)
            break;
        s32 err = scx_bpf_create_dsq(q, -1);
        if (err)
            return err;
    }
    return 0;
}

void BPF_STRUCT_OPS(ace_exit, struct scx_exit_info *ei)
{
    UEI_RECORD(uei, ei);
}

SCX_OPS_DEFINE(ace_ops,
    .enqueue = (void *)ace_enqueue,
    .dispatch = (void *)ace_dispatch,
    .tick = (void *)ace_tick,
    .init = (void *)ace_init,
    .exit = (void *)ace_exit,
    .name = "ace");
