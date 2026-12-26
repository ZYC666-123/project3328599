# SPDX-License-Identifier: Apache-2.0
# L1 mock by default. The optional compiler tools do not supply a kernel.
FROM openeuler/openeuler:24.03-lts-sp3@sha256:222de5517286fddcd8af26b4ccddd4776f6bc2865a4f0f48816935ce1ed0207c

# The base already has Python. Avoid fetching debuginfo, source, and EPOL
# metadata for a single runtime package from the SP3 release repository.
RUN dnf --disablerepo='*' --enablerepo=OS install -y python3 python3-pyyaml && dnf clean all
ARG WITH_BPF=0
RUN set -eu; case "$WITH_BPF" in \
    0) ;; \
    1) dnf --disablerepo=debuginfo --disablerepo=EPOL --disablerepo='*source' --setopt=max_parallel_downloads=8 install -y gcc make git clang llvm bpftool dwarves libbpf-devel \
          elfutils-libelf-devel zlib-devel pkgconf iproute; \
       dnf clean all; \
       for cmd in gcc make clang llvm-objdump bpftool pahole pkg-config ip tc; do command -v "$cmd"; done; \
       pkg-config --modversion libbpf; \
       echo 'int probe;' | clang -O2 -target bpf -x c -c -o /tmp/probe.o -; \
       llvm-objdump -h /tmp/probe.o; rm /tmp/probe.o ;; \
    *) echo "WITH_BPF must be 0 or 1" >&2; exit 2 ;; esac

WORKDIR /ace
ENV PYTHONPATH=/ace PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
COPY agent/ agent/
COPY config/ config/
COPY docker/smoke.py docker/smoke.py
RUN python3 docker/smoke.py

ENTRYPOINT ["python3", "-m", "agent.cli"]
CMD ["--help"]
