/* SPDX-License-Identifier: Apache-2.0 */
#include <ctype.h>
#include <errno.h>
#include <getopt.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <scx/common.h>
#include "scx_ace.bpf.skel.h"

static volatile sig_atomic_t stopping;
static void stop(int signo) { (void)signo; stopping = 1; }

static int number(const char *s, int min, int max)
{
    char *end;
    errno = 0;
    long n = strtol(s, &end, 10);
    return !isdigit((unsigned char)*s) || *end || errno || n < min || n > max ? -1 : (int)n;
}

/* Map each online CPU to its highest-level unified cache's sharing list. */
static int topology(struct scx_ace *skel)
{
    char groups[64][512];
    int count = 0, possible = libbpf_num_possible_cpus();
    if (possible < 1 || possible > 1024)
        return -1;
    for (int cpu = 0; cpu < possible; cpu++) {
        char path[160], shared[512] = "";
        int highest = 0;
        snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/online", cpu);
        FILE *f = fopen(path, "r");
        if (f) {
            int online = fgetc(f);
            fclose(f);
            if (online == '0') continue;
        }
        for (int idx = 0; idx < 32; idx++) {
            char dir[120], type[32];
            int level;
            snprintf(dir, sizeof(dir), "/sys/devices/system/cpu/cpu%d/cache/index%d", cpu, idx);
            snprintf(path, sizeof(path), "%s/level", dir);
            f = fopen(path, "r");
            if (!f) break;
            int ok = fscanf(f, "%d", &level);
            fclose(f);
            if (ok != 1) return -1;
            snprintf(path, sizeof(path), "%s/type", dir);
            f = fopen(path, "r");
            if (!f) return -1;
            ok = fscanf(f, "%31s", type);
            fclose(f);
            if (ok != 1) return -1;
            if (level <= highest || strcmp(type, "Unified")) continue;
            snprintf(path, sizeof(path), "%s/shared_cpu_list", dir);
            f = fopen(path, "r");
            if (!f) return -1;
            ok = fgets(shared, sizeof(shared), f) && strchr(shared, '\n');
            fclose(f);
            if (!ok) return -1;
            highest = level;
        }
        if (!highest) return -1;
        int i;
        for (i = 0; i < count && strcmp(shared, groups[i]); i++) {}
        if (i == count) {
            if (count == 64) return -1;
            strcpy(groups[count++], shared);
        }
        skel->rodata->cpu_queue[cpu] = i + 1;
    }
    skel->rodata->nr_groups = count;
    return count ? 0 : -1;
}

int main(int argc, char **argv)
{
    static const struct option opts[] = {
        {"slice-us", required_argument, NULL, 's'}, {"preempt-us", required_argument, NULL, 'p'},
        {"affinity", required_argument, NULL, 'a'}, {"help", no_argument, NULL, 'h'}, {}
    };
    int slice = 4000, preempt = 0, opt;
    const char *affinity = "none";
    while ((opt = getopt_long(argc, argv, "h", opts, NULL)) != -1) {
        switch (opt) {
        case 's': slice = number(optarg, 500, 50000); if (slice < 0) return 2; break;
        case 'p': preempt = number(optarg, 0, 50000); if (preempt < 0) return 2; break;
        case 'a': affinity = optarg; if (strcmp(affinity, "none") && strcmp(affinity, "llc")) return 2; break;
        case 'h': puts("scx_ace [--slice-us 500..50000] [--preempt-us 0..slice] [--affinity none|llc]"); return 0;
        default: return 2;
        }
    }
    if (optind != argc || preempt > slice) return 2;
    signal(SIGTERM, stop);
    signal(SIGINT, stop);
    struct scx_ace *skel = SCX_OPS_OPEN(ace_ops, scx_ace);
    skel->rodata->slice_ns = (unsigned long long)slice * 1000;
    skel->rodata->preempt_ns = (unsigned long long)preempt * 1000;
    if (!strcmp(affinity, "llc") && topology(skel)) {
        fprintf(stderr, "Cannot identify LLC topology for this host\n");
        scx_ace__destroy(skel);
        return 1;
    }
    SCX_OPS_LOAD(skel, ace_ops, scx_ace, uei);
    struct bpf_link *link = SCX_OPS_ATTACH(skel, ace_ops, scx_ace);
    while (!stopping && !UEI_EXITED(skel, uei)) sleep(1);
    bpf_link__destroy(link);
    UEI_REPORT(skel, uei);
    scx_ace__destroy(skel);
    return stopping ? 0 : 1;
}
