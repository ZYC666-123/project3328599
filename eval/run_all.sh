#!/usr/bin/env bash
# 评测唯一入口（骨架 v0.1）
# 依据: 团队仓 eval/README.md 的参数定义 与 docs/methodology.md v0.1 的固定变量
# 参数: --profile l1|l3 --baseline a|b|c --adaptive --reps 5
# 骨架模式只验证参数 / 流程 / 结果目录格式; 所有数据 measured=false, 不进入报告
set -euo pipefail

PROFILE="l3"
BASELINE="a"
ADAPTIVE=0
REPS=5
MODE="skeleton"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PY="$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)"
if [[ -z "$PY" ]]; then
  echo "python3 not found" >&2
  exit 2
fi

usage() {
  cat <<'EOF'
用法: run_all.sh [--profile l1|l3] [--baseline a|b|c] [--adaptive] [--reps N] [--mode skeleton|real]

  --profile    运行环境 profile, 默认 l3
  --baseline   a / b / c, 默认 a
  --adaptive   启用自适应策略 (骨架下仅记录参数, 不调用 policy_service)
  --reps       重复轮次, 默认 5
  --mode       skeleton (默认, 占位数据) | real (未接入, 需在 L3 数据机实现)

骨架模式产出目录 results/skeleton-*/ 被 .gitignore 排除; 其中 measured=false,
不得作为性能结论. 真实执行需在 L3 裸机上补齐负载命令与固定变量设置.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile)  PROFILE="$2";  shift 2 ;;
    --baseline) BASELINE="$2"; shift 2 ;;
    --adaptive) ADAPTIVE=1;    shift ;;
    --reps)     REPS="$2";    shift 2 ;;
    --mode)     MODE="$2";    shift 2 ;;
    -h|--help)  usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done

case "$PROFILE" in l1|l3) ;; *) echo "invalid --profile: $PROFILE" >&2; exit 2 ;; esac
case "$BASELINE" in a|b|c) ;; *) echo "invalid --baseline: $BASELINE" >&2; exit 2 ;; esac
case "$MODE" in skeleton|real) ;; *) echo "invalid --mode: $MODE" >&2; exit 2 ;; esac
if ! [[ "$REPS" =~ ^[1-9][0-9]*$ ]]; then
  echo "invalid --reps: $REPS" >&2
  exit 2
fi

if [[ "$MODE" == "real" ]]; then
  cat >&2 <<'EOF'
real mode is not wired in skeleton v0.1.
Required before a real run on the L3 host (team-repo docs/methodology.md v0.1):
  - cpuset 0-15, governor=performance, turbo off
  - nginx+wrk2, make -j16 source tree, sysbench+redis-benchmark installed
  - policy_service at /run/ace/policy.sock for --adaptive
  - warmup 10s discarded, 60s steady state, N=5
No fake data is produced. Exiting.
EOF
  exit 3
fi

TAG="$(date +%Y%m%d-%H%M%S)"
OUT="$ROOT/results/skeleton-${PROFILE}-b${BASELINE}-${TAG}"
mkdir -p "$OUT/raw" "$OUT/parts"
TAG_FILE="$OUT/params.json"
"$PY" - "$TAG_FILE" "$PROFILE" "$BASELINE" "$ADAPTIVE" "$REPS" "$MODE" <<'PY'
import json, sys
out, profile, baseline, adaptive, reps, mode = sys.argv[1:7]
data = {
    "profile": profile,
    "baseline": baseline,
    "adaptive": bool(int(adaptive)),
    "reps": int(reps),
    "mode": mode,
    "schema_version": "0.1",
}
with open(out, "w", encoding="utf-8") as fh:
    json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
    fh.write("\n")
PY

echo "[1/5] env-fingerprint"
"$PY" "$ROOT/eval/summarize.py" fingerprint \
  --out "$OUT/env-fingerprint.json" \
  --profile "$PROFILE" --baseline "$BASELINE" --reps "$REPS" --mode "$MODE"

echo "[2/5] 固定变量 (methodology v0.1 §5) - 骨架不修改系统"
echo "  cpuset=0-15  governor=performance  turbo=off  warmup=10s  steady=60s"
if [[ "$ADAPTIVE" -eq 1 ]]; then
  echo "  adaptive=1 记录完成; 骨架不连接 /run/ace/policy.sock"
fi

echo "[3/5] 预热 10s - 骨架跳过 (no measurement performed)"
echo "[4/5] workloads: latency / throughput / mixed, reps=$REPS"
for REP in $(seq 1 "$REPS"); do
  for WL in latency throughput mixed; do
    bash "$ROOT/eval/workloads/$WL.sh" \
      --out "$OUT/parts/rep-${REP}-${WL}.json" \
      --rep "$REP" --profile "$PROFILE" --baseline "$BASELINE" \
      --mode "$MODE" --duration 60 --warmup 10
  done
  "$PY" "$ROOT/eval/summarize.py" merge --dir "$OUT" --rep "$REP"
done

echo "[5/5] summary + plots"
"$PY" "$ROOT/eval/summarize.py" summary --dir "$OUT" --reps "$REPS"
"$PY" "$ROOT/eval/plots/make_plots.py" --dir "$OUT"

echo
echo "结果目录: $OUT"
echo "状态: skeleton / measured=false - 全部为占位数据, 不可写入报告"
