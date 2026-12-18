#!/usr/bin/env bash
# 延迟型负载: nginx + wrk2 定速压测
# 指标: p50 / p99 / p999 延迟、HTTP 非 2xx 占比 error_rate、socket 超时数
# 依据: 团队仓 eval/README.md 与 docs/methodology.md v0.2 第 4 节
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)"
if [[ -z "$PY" ]]; then
  echo "python3 not found" >&2
  exit 2
fi

exec "$PY" "$HERE/_emit.py" --workload latency "$@"
