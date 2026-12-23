// SPDX-License-Identifier: GPL-2.0
#include <linux/bpf.h>
#include <linux/pkt_cls.h>
#include <linux/if_ether.h>
#include <linux/ip.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_endian.h>

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 2);
    __type(key, __u32);
    __type(value, __u64);
} ace_dscp SEC(".maps");

SEC("tc")
int ace_egress(struct __sk_buff *skb)
{
    void *end = (void *)(long)skb->data_end;
    struct ethhdr *eth = (void *)(long)skb->data;
    struct iphdr *ip = (void *)(eth + 1);
    __u32 key;

    if ((void *)ip > end || eth->h_proto != bpf_htons(ETH_P_IP))
        return TC_ACT_OK;
    if ((void *)(ip + 1) > end || ip->version != 4 || ip->ihl < 5 ||
        (void *)ip + ip->ihl * 4 > end || bpf_ntohs(ip->tot_len) < ip->ihl * 4)
        return TC_ACT_OK;

    __u32 dscp = ip->tos >> 2;
    __u32 cls = dscp >> 3, drop = dscp & 7;
    if (dscp == 46 || (cls >= 1 && cls <= 4 &&
                       (drop == 2 || drop == 4 || drop == 6))) {
        key = 0; /* EF or AF11..AF43 */
    } else if (dscp == 0) {
        key = 1; /* BE / CS0 */
        skb->mark |= 0x40000000u;
    } else {
        return TC_ACT_OK;
    }
    __u64 *count = bpf_map_lookup_elem(&ace_dscp, &key);
    if (count)
        __sync_fetch_and_add(count, 1);
    return TC_ACT_OK;
}

char LICENSE[] SEC("license") = "GPL";
