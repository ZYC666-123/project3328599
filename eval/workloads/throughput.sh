#!/usr/bin/env bash
# 吞吐型负载: 固定源码树 make -j<N> 并行编译（N 按 CPU 数自动取，不写死）
# 指标: 总耗时、CPU 利用率
# 源码树由 ACE_BUILD_TREE 或 --src 指定，见 eval/README-运行说明.md
# 依据: 团队仓 eval/README.md 与 docs/methodology.md v0.1 第 4 节
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)"
if [[ -z "$PY" ]]; then
  echo "python3 not found" >&2
  exit 2
fi

exec "$PY" "$HERE/_emit.py" --workload throughput "$@"
