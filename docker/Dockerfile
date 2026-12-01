# SPDX-License-Identifier: Apache-2.0
FROM openeuler/openeuler:24.03-lts-sp3

# 用户态工具链：编译 eBPF / scx，运行 Agent，抓 cgroup 与 tc。
# 镜像跑在宿主 6.12 内核上，sched_ext 由宿主提供，通过 -v 挂载。
RUN dnf install -y \
        python3 python3-pyyaml \
        clang llvm libbpf-devel bpftool dwarves \
        make git iproute-tc \
    && dnf clean all \
    && rm -rf /var/cache/dnf

WORKDIR /ace
COPY . /ace

ENV PYTHONPATH=/ace \
    PYTHONUNBUFFERED=1

ENTRYPOINT ["python3", "-m", "agent.cli"]
CMD ["--help"]
