// SPDX-License-Identifier: Apache-2.0
#ifndef ACE_CPU_WINDOW_H
#define ACE_CPU_WINDOW_H
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct cpu_ticks {
    unsigned long long total, idle;
    bool selected;
};

/* cpuset.cpus.effective is a kernel-generated list, e.g. 0-3,8,10-11. */
static bool select_cpus(struct cpu_ticks *cpus, int count, const char *list)
{
    char *end;
    while (*list >= '0' && *list <= '9') {
        long first = strtol(list, &end, 10), last = first;
        if (*end == '-') {
            list = end + 1;
            last = strtol(list, &end, 10);
            if (end == list)
                return false;
        }
        if (last < first || last >= count)
            return false;
        for (long i = first; i <= last; i++)
            cpus[i].selected = true;
        if (*end == '\0' || (*end == '\n' && !end[1]))
            return true;
        if (*end != ',')
            return false;
        list = end + 1;
    }
    return false;
}

static void record_ticks(struct cpu_ticks *cpus, int count, const char *line)
{
    unsigned int id;
    unsigned long long u, n, s, idle, io, irq, soft, steal;
    if (sscanf(line, "cpu%u %llu %llu %llu %llu %llu %llu %llu %llu",
               &id, &u, &n, &s, &idle, &io, &irq, &soft, &steal) == 9 &&
        id < (unsigned int)count) {
        cpus[id].total = u + n + s + idle + io + irq + soft + steal;
        cpus[id].idle = idle + io;
    }
}

static int compare_util(const void *a, const void *b)
{
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

/* Occupancy of all tasks on the selected CPUs, not per-cgroup usage. */
static int cpu_window(const struct cpu_ticks *prev, const struct cpu_ticks *curr,
                      int count, double *values, int *busy)
{
    int n = 0;
    *busy = 0;
    for (int i = 0; i < count; i++) {
        if (prev[i].selected != curr[i].selected)
            return 0;
        if (!curr[i].selected)
            continue;
        if (!prev[i].total || curr[i].total <= prev[i].total || curr[i].idle < prev[i].idle)
            return 0;
        unsigned long long total = curr[i].total - prev[i].total;
        unsigned long long idle = curr[i].idle - prev[i].idle;
        if (idle > total)
            return 0;
        values[n] = (double)(total - idle) / total;
        if (values[n++] >= 0.90)
            (*busy)++;
    }
    qsort(values, n, sizeof(*values), compare_util);
    return n;
}

static bool psi_some(const char *line, double *value)
{
    double percent;
    char delimiter;
    if (sscanf(line, "some avg10=%lf%c", &percent, &delimiter) != 2 ||
        (delimiter != ' ' && delimiter != '\n') || !(percent >= 0 && percent <= 100))
        return false;
    *value = percent / 100.0;
    return true;
}
#endif
