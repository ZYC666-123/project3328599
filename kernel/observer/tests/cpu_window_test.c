// SPDX-License-Identifier: Apache-2.0
#include <assert.h>
#include "../cpu_window.h"

int main(void)
{
    struct cpu_ticks prev[32] = {0}, curr[32] = {0};
    double values[32], psi = 0;
    int busy;
    assert(select_cpus(prev, 32, "0,2-3\n"));
    assert(select_cpus(curr, 32, "0,2-3"));
    for (int i = 0; i < 32; i++)
        prev[i].total = 100;
    record_ticks(curr, 32, "cpu0 190 0 0 10 0 0 0 0 0 0");
    record_ticks(curr, 32, "cpu2 110 0 0 80 10 0 0 0 0 0");
    record_ticks(curr, 32, "cpu3 200 0 0 0 0 0 0 0 0 0");
    assert(cpu_window(prev, curr, 32, values, &busy) == 3);
    assert(values[0] == .1 && values[1] == .9 && values[2] == 1 && busy == 2);
    curr[2].total = 90;
    assert(!cpu_window(prev, curr, 32, values, &busy));
    assert(!select_cpus(curr, 32, "32"));
    assert(!select_cpus(curr, 32, "2-1"));
    assert(psi_some("some avg10=0.00 avg60=0.00\n", &psi) && psi == 0);
    assert(psi_some("some avg10=50.00 avg60=1\n", &psi) && psi == .5);
    assert(!psi_some("some avg10=invalid\n", &psi));
    assert(!psi_some("full avg10=0.00 avg60=0\n", &psi));
    return 0;
}
