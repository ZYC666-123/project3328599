# SPDX-License-Identifier: Apache-2.0
# D4 L1 image: openEuler 24.03-LTS-SP3 userspace on the host 6.12.x kernel.
# Build from the repository root:
#   docker build -f docker/Dockerfile -t ace-agent:dev .
FROM openeuler/openeuler:24.03-lts-sp3

# 用户态工具链：编译 eBPF / scx，运行 Agent，抓 cgroup 与 tc。
# sched_ext 由宿主内核提供；容器不包含或替换宿主内核。
RUN dnf install -y \
        python3 python3-pyyaml \
        clang llvm libbpf-devel bpftool dwarves \
        make git iproute-tc \
    && python3 -c "import yaml; print('PyYAML', yaml.__version__)" \
    && dnf clean all \
    && rm -rf /var/cache/dnf

WORKDIR /ace
COPY . /ace

ENV PYTHONPATH=/ace \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Build-time D4 smoke test: prove the CLI imports and the L1 mock/simulated
# profile can execute inside the openEuler userspace image.
RUN python3 -m agent.cli --help >/dev/null \
    && python3 -m agent.cli run \
        --profile config/profiles/l1.yaml \
        --steps 2 \
        --interval 0.01 \
        --log /tmp/ace-d4-decisions.jsonl \
        --summary-json /tmp/ace-d4-summary.json \
        --quiet \
    && python3 -c "import json; p='/tmp/ace-d4-summary.json'; d=json.load(open(p, encoding='utf-8')); assert d['windows'] == 2 and d['failed'] == 0 and d['degraded'] is False, d; print('D4 L1 image smoke test: PASS')" \
    && rm -f /tmp/ace-d4-decisions.jsonl /tmp/ace-d4-summary.json

ENTRYPOINT ["python3", "-m", "agent.cli"]
CMD ["--help"]
