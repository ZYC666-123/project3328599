#!/usr/bin/env bash
# 混合型负载: sysbench cpu + redis-benchmark 并发
# 指标: p99、吞吐、上下文切换次数
# 依据: 团队仓 eval/README.md 与 docs/methodology.md v0.1 第 4 节
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)"
if [[ -z "$PY" ]]; then
  echo "python3 not found" >&2
  exit 2
fi

exec "$PY" "$HERE/_emit.py" --workload mixed "$@"
