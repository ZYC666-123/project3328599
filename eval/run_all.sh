#!/usr/bin/env bash
# 评测唯一入口
# 依据: 团队仓 eval/README.md 的参数定义 与 docs/methodology.md 的固定变量（§5）
# 版本说明: 正文只引用章节号、不写 v0.x。团队 methodology 每次升版都重排章节，
# 而本地副本的版本号无法实时核实；写死版本号会随团队升版变成错误陈述，
# 章节号则稳定。目录布局对应 §8，固定变量对应 §5。
# 参数: --profile l1|l2-bare|l2-vm --baseline a|b|c --adaptive --policy NAME --reps 5
#       --mode skeleton|real --cpuset LIST --server-cpus LIST --client-cpus LIST
#       --duration SEC --warmup SEC --skip-fixed-vars
#
# 结果目录（methodology §8）: results/<date>-<profile>-<workload>-<policy-or-adaptive>/
#   每个 workload 一个目录，raw/ 放该 workload 的 N 次原始数据；
#   adaptive 轮次另有 run-rep-<N>-<workload>/ 放该轮的 decisions.jsonl、
#   agent-summary.json、lifecycle.json 与 Agent 日志。
#
# skeleton  只验证参数 / 流程 / 结果目录格式；所有数据 measured=false，不进入报告。
# real      执行真实负载并采集数据；依赖缺失则失败退出，绝不产出伪数据。
#
# 固定变量（methodology §5）: governor=performance、turbo=off、绑 P 核、预热 10s、
# 稳态 60s。绑核集合由本机拓扑探测得到（见 --cpuset），既不写死 0-15，也不按 nproc 取全核：
# 全核会把 E 核一起绑进来，吞吐与延迟指标都被拉偏。
# --profile 取值与 methodology 的层级名同名：l1=L1 Docker、l2-bare=L2-bare 裸机、l2-vm=L2-vm OVA 虚机。
# 旧值 l3 唯一指向裸机，过渡期按 l2-bare 处理并告警；旧值 l2 在历史上被同时用于虚机与裸机，
# 无唯一含义，直接拒绝——否则目录名会把裸机数据标成虚机。
set -euo pipefail

PROFILE="l2-bare"
BASELINE="a"
ADAPTIVE=0
POLICY="scx_rusty"
REPS=5
MODE="skeleton"
CPUSET=""
CPUSET_SRC=""     # 探测来源；all_cpus_fallback = 未取到 P/E 证据、兜底绑全核
SERVER_CPUS=""    # mixed 分核：Redis 服务端允许 CPU；与 CLIENT_CPUS 同时给出
CLIENT_CPUS=""    # mixed 分核：redis-benchmark 允许 CPU
SKIP_FIXED_VARS=0
DURATION=60
WARMUP=10
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PY="$(command -v python3 2>/dev/null || command -v python 2>/dev/null || true)"
if [[ -z "$PY" ]]; then
  echo "python3 not found" >&2
  exit 2
fi

usage() {
  cat <<'EOF'
用法: run_all.sh [选项]

  --profile NAME         运行环境 profile，默认 l2-bare
                         l1=L1 Docker；l2-bare=L2-bare 裸机数据机；
                         l2-vm=L2-vm OVA 虚机
                         旧值 l3 按 l2-bare 处理（告警）；l2 不接受
  --baseline a|b|c       a=原生 EEVDF；b=固定单策略；c=openEuler 6.6 默认内核
                         real 模式下：A 要求 sched_ext 初始 disabled 且无 owner；
                         B 由脚本启动/停止自己持有的 --policy（默认 scx_rusty），
                         不接管、不 pkill 外部 scheduler；结束自动停自己的 PID；
                         C 仅在 6.6 内核执行并标记 appendix=true（目录名带 appendix），
                         不与 L2-bare 主数据合并
  --adaptive             启用自适应策略（连接 policy_service）；real 模式按
                         workload×rep 启动/停止 Agent，并逐轮校验摘要/日志
  --policy NAME          基线 b 固定的策略名，默认 scx_rusty（写入目录名与指纹）
  --reps N               重复轮次，默认 5
  --mode skeleton|real   skeleton=占位数据（默认）；real=真实测量
  --cpuset LIST          绑核列表，默认按本机拓扑探测 P 核全集（summarize.py cpuset）
                         取不到 P/E 证据时兜底绑全部核（含 E 核）并在 stderr 提示；
                         判定来源写入 env-fingerprint.json 的 cpuset_source，
                         all_cpus_fallback = 未确认，此结果仅适用于非大小核机器
  --server-cpus LIST     mixed 分核布局：Redis 服务端必须实际亲和到的 CPU 列表
  --client-cpus LIST     mixed 分核布局：redis-benchmark 绑定的 CPU 列表
                         两项必须同时给出，且不相交、不共享 SMT 兄弟、均在 --cpuset 内；
                         sysbench/预热/nginx 仍使用 --cpuset。省略时维持旧单 cpuset 行为。
                         real 模式启动前会校验 redis-server 实际亲和，不匹配即退出 4
  --duration SEC         稳态时长，默认 60
  --warmup SEC           预热时长，默认 10
  --skip-fixed-vars      不改 governor / turbo（仅调试用，正式数据必须为 0）
  -h, --help             显示本帮助并退出

产物目录（每个 workload 一个，methodology §8）:
  skeleton  -> results/skeleton-<date>-<profile>-<workload>-<policy>/
  real      -> results/<date>-<profile>-<workload>-<policy>/
    两类都在 .gitignore 的 results/ 排除范围内，均不入库
    内部: raw/rep-<N>.json、parts/rep-<N>.json、summary.json、env-fingerprint.json
          rep-<N>-*.png（make_plots.py 产出）
    adaptive real 轮次另有 run-rep-<N>-<workload>/:
      decisions.jsonl、agent-summary.json、lifecycle.json、
      agent.stdout.log、agent.stderr.log、validate.log

退出码: 0 成功；2 参数错误
        3 real 模式依赖/内核状态不符（profile 与机器形态不符、adaptive 缺 policy socket、
          baseline A/B sched_ext 状态不符或基线 B 调度器启动失败、baseline C 非 6.6 内核）
        4 负载依赖缺失 / 编译源树不存在 / mixed 分核 Redis 亲和不符
          （E_DEPENDENCY、E_SRCTREE、E_REDIS_AFFINITY）
        5 负载执行失败（warmup / build / clean / wrk2 / redis / sysbench）
        6 负载输出解析失败（E_PARSE，工具版本与预期不符）
        固定变量设置失败不单独占用退出码：降级为 fixed_vars.applied=partial 并继续
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile)          PROFILE="$2";  shift 2 ;;
    --baseline)         BASELINE="$2"; shift 2 ;;
    --adaptive)         ADAPTIVE=1;    shift ;;
    --policy)           POLICY="$2";   shift 2 ;;
    --reps)             REPS="$2";     shift 2 ;;
    --mode)             MODE="$2";     shift 2 ;;
    --cpuset)           CPUSET="$2";   shift 2 ;;
    --server-cpus)      SERVER_CPUS="$2"; shift 2 ;;
    --client-cpus)      CLIENT_CPUS="$2"; shift 2 ;;
    --duration)         DURATION="$2"; shift 2 ;;
    --warmup)           WARMUP="$2";   shift 2 ;;
    --skip-fixed-vars)  SKIP_FIXED_VARS=1; shift ;;
    -h|--help)          usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done

# 旧参数名过渡：l3 语义唯一（一直是裸机数据机），可直接归一化；l2 无唯一含义，不做猜测。
if [[ "$PROFILE" == "l3" ]]; then
  echo "  [warn] --profile l3 为旧参数名，按 l2-bare 处理；请改用 --profile l2-bare" >&2
  PROFILE="l2-bare"
fi
if [[ "$PROFILE" == "l2" ]]; then
  echo "invalid --profile: l2 无唯一含义。L2-bare 裸机用 l2-bare；L2-vm OVA 虚机用 l2-vm" >&2
  exit 2
fi
case "$PROFILE" in
  l1|l2-bare|l2-vm) ;;
  *) echo "invalid --profile: $PROFILE (expected l1|l2-bare|l2-vm)" >&2; exit 2 ;;
esac
case "$BASELINE" in a|b|c) ;; *) echo "invalid --baseline: $BASELINE" >&2; exit 2 ;; esac
case "$MODE" in skeleton|real) ;; *) echo "invalid --mode: $MODE" >&2; exit 2 ;; esac
for v in "$REPS" "$DURATION" "$WARMUP"; do
  [[ "$v" =~ ^[0-9]+$ ]] || { echo "invalid numeric argument: $v" >&2; exit 2; }
done
[[ "$REPS" -ge 1 ]] || { echo "--reps must be >= 1" >&2; exit 2; }

# 绑核集合: 未指定时按**本机 P 核全集**探测，不再用 0-(nproc-1)。
# 原因: methodology §2 的 0-15 是 B 开发机（8P+16E）的实测值，只对那台机器成立；
# 而 0-(nproc-1) 会把 E 核一起绑进来，吞吐与延迟指标都会被 E 核拉偏。
# 探测有两种"不理想"结局，必须区分，不能都算成功：
#   all_cpus_fallback  探测走通了，但没有 P/E 证据，兜底绑全部核 -> 要显式提示
#   nproc_fallback     探测完全没输出，按 nproc 绑全部核     -> 要告警
if [[ -z "$CPUSET" ]]; then
  if [[ -n "$PY" ]]; then
    # 一次探测同时取 cpuset 与 source。--json 的 stdout 是完整判定记录，返回 2 时
    # 也照样写出，故用 || true 保住内容、又不在 pipefail 下触发 set -e。
    # 不调两次 cpuset：两次探测之间 sysfs/cpufreq 若有变化，会把 cpuset 与 source 错配。
    _CJ="$("$PY" "$ROOT/eval/summarize.py" cpuset --json 2>/dev/null || true)"
    if [[ -n "$_CJ" ]]; then
      _CP="$("$PY" -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    d = {}
print(d.get("cpuset") or "")
print(d.get("source") or "unknown")
' <<<"$_CJ" 2>/dev/null || true)"
      CPUSET="$(printf '%s\n' "$_CP" | sed -n '1p')"
      CPUSET_SRC="$(printf '%s\n' "$_CP" | sed -n '2p')"
    fi
  fi
  if [[ -z "$CPUSET" ]]; then
    NPROC_N="$(nproc 2>/dev/null || echo 1)"
    if [[ "$NPROC_N" -le 1 ]]; then CPUSET="0"; else CPUSET="0-$((NPROC_N - 1))"; fi
    CPUSET_SRC="nproc_fallback"
    echo "[warn] P 核探测无输出，退回全核 cpuset=$CPUSET；若本机为大小核架构，请手工 --cpuset" >&2
  elif [[ "$CPUSET_SRC" == "all_cpus_fallback" ]]; then
    # 这是最危险的静默路径：探测"成功"了，只是没拿到 P/E 证据。在大小核机器上
    # 等于把 E 核一起绑进来，duration_s / cpu_util / p99 全被拉偏，而事后从数据
    # 本身完全看不出错在哪。所以这里必须出声，不能只写进 proof 字段了事。
    echo "[warn] 未取到 P/E 拓扑证据，已兜底绑全部核 cpuset=$CPUSET（含 E 核）。" >&2
    echo "       若本机为大小核架构，请先确认 P 核全集再显式 --cpuset 重跑；" >&2
    echo "       判定证据见 env-fingerprint.json 的 cpuset_source / cpuset_proof.note。" >&2
  else
    echo "[info] cpuset=$CPUSET source=$CPUSET_SRC" >&2
  fi
fi

# ---------- profile 与机器形态一致性 ----------
# --profile 只决定结果目录命名与指纹标注，本身不改运行行为。正因为不会报错才危险：
# 标签与实际形态不符，数据来源就无法自证，故 real 模式强制校验，不符直接退出。
virt_of_host() {
  if ! command -v systemd-detect-virt >/dev/null 2>&1; then
    echo "unknown"
    return 0
  fi
  local v
  v="$(systemd-detect-virt 2>/dev/null || true)"
  echo "${v:-none}"
}

assert_profile_matches_host() {
  local virt expect
  virt="$(virt_of_host)"
  case "$PROFILE" in
    l2-bare) expect="none" ;;
    l2-vm)   expect="not-none" ;;
    *)       return 0 ;;   # l1 容器：sched_ext / cpufreq 均不适用，只作趋势参考
  esac

  if [[ "$expect" == "none" ]]; then
    if [[ "$virt" == "none" ]]; then return 0; fi
  else
    if [[ "$virt" != "none" && "$virt" != "unknown" ]]; then return 0; fi
  fi

  echo "E_PROFILE: --profile $PROFILE 与本机形态不符（virtualization=$virt）" >&2
  if [[ "$PROFILE" == "l2-bare" ]]; then
    echo "  l2-bare 要求裸机：systemd-detect-virt 应输出 none；在 VM 内请改用 --profile l2-vm" >&2
  else
    echo "  l2-vm 要求虚机：在裸机上请改用 --profile l2-bare" >&2
  fi
  return 3
}

assert_baseline_c_host() {
  local rel
  rel="$(uname -r 2>/dev/null || true)"
  if [[ "$rel" != "6.6" && "$rel" != 6.6.* ]]; then
    echo "E_BASELINE_C: --baseline c 仅在 openEuler 6.6（L2-stock/L2-vm）执行；当前内核 '$rel'" >&2
    echo "  6.12 主环境请用 --baseline a 或 b；基线 C 仅作 appendix，不与 L2-bare 主数据合并" >&2
    return 3
  fi
  return 0
}

# ---------- mixed 分核布局预检 ----------
# 在跑任何 workload 之前 fail-fast，避免 latency/throughput 跑完才在 mixed 才发现 CPU 布局或 Redis 亲和不对。
if [[ -n "$SERVER_CPUS" || -n "$CLIENT_CPUS" ]]; then
  PLACE_ARGS=(--check-placement --cpuset "$CPUSET" \
              --server-cpus "$SERVER_CPUS" --client-cpus "$CLIENT_CPUS")
  if [[ "$MODE" == "real" ]]; then
    PLACE_ARGS+=(--verify-redis)
  fi
  "$PY" "$ROOT/eval/workloads/run_mixed.py" "${PLACE_ARGS[@]}" || exit $?
fi

if [[ "$MODE" == "real" ]]; then
  assert_profile_matches_host || exit 3
  if [[ "$ADAPTIVE" -eq 0 && "$BASELINE" == "c" ]]; then
    assert_baseline_c_host || exit 3
  fi
else
  echo "  [info] skeleton: virtualization=$(virt_of_host)（不校验 profile 与形态是否一致）"
fi

# ---------- 结果目录命名 ----------
# methodology §8: results/<date>-<profile>-<workload>-<policy-or-adaptive>/
# <policy-or-adaptive> 段同时承担基线标识，基线信息不丢：
#   a-eevdf                 基线 A（sched_ext 不加载）
#   b-<policy>              基线 B（固定单策略，默认 b-scx_rusty）
#   c-6.6-eevdf-appendix    基线 C（openEuler 6.6 默认内核，仅附录）
#   adaptive                自适应轮次
APPENDIX=0
if [[ "$ADAPTIVE" -eq 1 ]]; then
  POLICY_TAG="adaptive"
else
  case "$BASELINE" in
    a) POLICY_TAG="a-eevdf" ;;
    b) POLICY_TAG="b-${POLICY}" ;;
    c) POLICY_TAG="c-6.6-eevdf-appendix"; APPENDIX=1 ;;
  esac
fi

TAG="$(date +%Y%m%d-%H%M%S)"
make_out_dir() {
  local wl="$1"
  if [[ "$MODE" == "real" ]]; then
    echo "$ROOT/results/${TAG}-${PROFILE}-${wl}-${POLICY_TAG}"
  else
    echo "$ROOT/results/skeleton-${TAG}-${PROFILE}-${wl}-${POLICY_TAG}"
  fi
}

# ---------- 基线状态检查与基线 B 调度器所有权 ----------
# sched_ext sysfs 是内核实际状态的权威来源；不按进程名猜 owner。
# 允许用 ACE_SCHED_EXT_DIR 指向临时目录做无特权单测，生产默认 /sys/kernel/sched_ext。
SCHED_EXT_DIR="${ACE_SCHED_EXT_DIR:-/sys/kernel/sched_ext}"
SCHED_OWNER_PID=""
SCHED_OWNER_DIR=""
SCHED_OWNER_LOG=""
ADAPTIVE_PID=""
ADAPTIVE_STOP_RC=0

read_sched_ext_state() {
  if [[ ! -r "$SCHED_EXT_DIR/state" ]]; then
    echo "E_SCHED_EXT: cannot read $SCHED_EXT_DIR/state (sched_ext sysfs missing or unreadable)" >&2
    return 1
  fi
  tr -d '[:space:]' < "$SCHED_EXT_DIR/state"
}

read_sched_ext_ops() {
  if [[ -r "$SCHED_EXT_DIR/root/ops" ]]; then
    tr -d '[:space:]' < "$SCHED_EXT_DIR/root/ops"
  fi
}

ops_matches_policy() {
  local ops="${1#scx_}" policy="${2#scx_}"
  [[ -n "$ops" && "$ops" == "$policy" ]]
}

assert_baseline_a_ready() {
  local state ops
  if ! state="$(read_sched_ext_state)"; then
    return 3
  fi
  if [[ "$state" != "disabled" ]]; then
    echo "E_SCHED_EXT: --baseline a requires sched_ext state=disabled, got '$state'; refusing to run with an active/external scheduler" >&2
    return 3
  fi
  ops="$(read_sched_ext_ops || true)"
  if [[ -n "$ops" ]]; then
    echo "E_SCHED_EXT: --baseline a requires no sched_ext owner, but root/ops='$ops' (state=$state)" >&2
    return 3
  fi
  return 0
}

stop_owned_scheduler() {
  local pid="${SCHED_OWNER_PID:-}"
  if [[ -z "$pid" ]]; then
    return 0
  fi
  SCHED_OWNER_PID=""
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 50); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.1
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -KILL "$pid" 2>/dev/null || true
    fi
  fi
  wait "$pid" 2>/dev/null || true
}

start_baseline_b_scheduler() {
  local bin="" state ops i
  if ! state="$(read_sched_ext_state)"; then
    return 3
  fi
  if [[ "$state" != "disabled" ]]; then
    echo "E_SCHED_EXT: --baseline b requires initial sched_ext state=disabled, got '$state'; refusing to take over an external scheduler" >&2
    return 3
  fi
  ops="$(read_sched_ext_ops || true)"
  if [[ -n "$ops" ]]; then
    echo "E_SCHED_EXT: --baseline b requires no sched_ext owner before start, but root/ops='$ops' (state=$state)" >&2
    return 3
  fi

  if [[ -n "${SCX_BIN_DIR:-}" ]]; then
    bin="$SCX_BIN_DIR/$POLICY"
  else
    bin="$(command -v "$POLICY" 2>/dev/null || true)"
  fi
  if [[ -z "$bin" || ! -x "$bin" ]]; then
    echo "E_SCX_BIN: --baseline b requires executable $POLICY (set SCX_BIN_DIR or add it to PATH)" >&2
    return 3
  fi

  SCHED_OWNER_DIR="$ROOT/results/.scheduler-${TAG}"
  mkdir -p "$SCHED_OWNER_DIR"
  SCHED_OWNER_LOG="$SCHED_OWNER_DIR/scheduler.log"
  "$bin" >"$SCHED_OWNER_LOG" 2>&1 &
  SCHED_OWNER_PID=$!
  echo "$SCHED_OWNER_PID" > "$SCHED_OWNER_DIR/pid"

  for i in $(seq 1 50); do
    if ! kill -0 "$SCHED_OWNER_PID" 2>/dev/null; then
      echo "E_SCHED_EXT: $POLICY exited before registering (see $SCHED_OWNER_LOG)" >&2
      tail -n 20 "$SCHED_OWNER_LOG" >&2 || true
      wait "$SCHED_OWNER_PID" 2>/dev/null || true
      SCHED_OWNER_PID=""
      return 3
    fi
    state="$(read_sched_ext_state 2>/dev/null || true)"
    ops="$(read_sched_ext_ops || true)"
    if [[ "$state" == "enabled" ]] && ops_matches_policy "$ops" "$POLICY"; then
      echo "  baseline=b scheduler=$POLICY pid=$SCHED_OWNER_PID state=$state ops=$ops"
      return 0
    fi
    sleep 0.1
  done

  echo "E_SCHED_EXT: $POLICY did not register within 5s (state=${state:-?}, ops=${ops:-?}); see $SCHED_OWNER_LOG" >&2
  tail -n 20 "$SCHED_OWNER_LOG" >&2 || true
  stop_owned_scheduler
  return 3
}

assert_baseline_b_running() {
  local state ops
  if [[ -z "$SCHED_OWNER_PID" ]] || ! kill -0 "$SCHED_OWNER_PID" 2>/dev/null; then
    echo "E_SCHED_EXT: owned $POLICY process is not running (pid=${SCHED_OWNER_PID:-none})" >&2
    return 3
  fi
  if ! state="$(read_sched_ext_state)"; then
    return 3
  fi
  ops="$(read_sched_ext_ops || true)"
  if [[ "$state" != "enabled" ]] || ! ops_matches_policy "$ops" "$POLICY"; then
    echo "E_SCHED_EXT: --baseline b expected state=enabled ops=$POLICY, got state=$state ops=${ops:-none}" >&2
    return 3
  fi
  return 0
}

assert_baseline_state() {
  # adaptive 由 policy_service 管理调度器；skeleton/非 real 不触碰内核。
  if [[ "$MODE" != "real" || "$ADAPTIVE" -eq 1 ]]; then
    return 0
  fi
  case "$BASELINE" in
    a) assert_baseline_a_ready ;;
    b) assert_baseline_b_running ;;
    *) return 0 ;;
  esac
}

stop_baseline_b_scheduler() {
  local pid="${SCHED_OWNER_PID:-}" state i
  if [[ -z "$pid" ]]; then
    return 0
  fi
  stop_owned_scheduler
  for i in $(seq 1 30); do
    state="$(read_sched_ext_state 2>/dev/null || true)"
    if [[ "$state" == "disabled" ]]; then
      echo "  baseline=b scheduler stopped (pid=$pid, state=disabled)"
      return 0
    fi
    sleep 0.1
  done
  echo "E_SCHED_EXT: scheduler pid=$pid stopped but sched_ext state=${state:-?} (expected disabled)" >&2
  return 3
}

# ---------- adaptive Agent 生命周期（每个 workload × rep 一份） ----------
pid_is_alive() {
  local pid="${1:-}" st
  [[ -n "$pid" ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  # 已退出但尚未 wait 的子进程是 zombie，kill -0 仍成功；必须看进程状态。
  st="$(ps -o stat= -p "$pid" 2>/dev/null | tr -d '[:space:]' || true)"
  [[ -z "$st" || "$st" != Z* ]]
}

start_adaptive_agent() {
  local round_dir="$1" steps="$2"
  mkdir -p "$round_dir"
  (
    cd "$ROOT"
    exec "$PY" -m agent.cli run \
      --profile config/profiles/l2.yaml \
      --steps "$steps" --interval 1 \
      --log "$round_dir/decisions.jsonl" --quiet
  ) >"$round_dir/agent.stdout.log" 2>"$round_dir/agent.stderr.log" &
  ADAPTIVE_PID=$!
  echo "  adaptive Agent started: pid=$ADAPTIVE_PID steps=$steps profile=config/profiles/l2.yaml log=$round_dir/decisions.jsonl"
}

stop_adaptive_agent() {
  local pid="${ADAPTIVE_PID:-}"
  local i
  ADAPTIVE_STOP_RC=0
  if [[ -z "$pid" ]]; then
    return 0
  fi
  ADAPTIVE_PID=""
  if pid_is_alive "$pid"; then
    kill -TERM "$pid" 2>/dev/null || true
    for i in $(seq 1 100); do
      pid_is_alive "$pid" || break
      sleep 0.1
    done
    if pid_is_alive "$pid"; then
      echo "  [warn] adaptive Agent pid=$pid did not exit after SIGTERM; sending SIGKILL" >&2
      kill -KILL "$pid" 2>/dev/null || true
    fi
  fi
  # 不能放进 $(...) 调用：命令替换会开子 shell，wait 拿不到父 shell 的子进程。
  wait "$pid" 2>/dev/null || ADAPTIVE_STOP_RC=$?
  return 0
}

finalize_adaptive_round() {
  local round_dir="$1" alive="$2" steps="$3" exit_code="$4"
  local validate_rc=0 result
  ( cd "$ROOT" && "$PY" -m agent.cli validate decisions "$round_dir/decisions.jsonl" ) \
    >"$round_dir/validate.log" 2>&1 || validate_rc=$?
  result="$("$PY" - "$round_dir/lifecycle.json" "$round_dir/agent-summary.json" "$round_dir" "$alive" "$exit_code" "$validate_rc" "$steps" <<'PY'
import json
import os
import sys

out, summary_path, round_dir, alive, exit_code, validate_rc, steps = sys.argv[1:]
alive = alive == "1"
exit_code = int(exit_code)
validate_rc = int(validate_rc)
reasons = []
if not alive:
    reasons.append("Agent 在 workload 结束时已不在运行")
if exit_code == 130:
    reasons.append("Agent interrupted (exit 130)")
elif exit_code != 0:
    reasons.append("Agent failed (exit %d); see agent.stderr.log" % exit_code)
if validate_rc != 0:
    reasons.append("validate decisions exited %d; see validate.log" % validate_rc)

summary_ok = False
summary_reasons = []
try:
    with open(summary_path, encoding="utf-8") as f:
        doc = json.load(f)
except Exception as exc:
    summary_reasons.append("agent-summary.json missing or unreadable: %s" % exc)
else:
    dq = doc.get("data_quality") or {}
    if doc.get("windows") != dq.get("requested_windows"):
        summary_reasons.append(
            "windows=%r != data_quality.requested_windows=%r"
            % (doc.get("windows"), dq.get("requested_windows")))
    if dq.get("reportable") is not True:
        summary_reasons.append("data_quality.reportable=%r" % (dq.get("reportable"),))
    if doc.get("failed") != 0:
        summary_reasons.append("failed=%r" % (doc.get("failed"),))
    if doc.get("degraded") is not False:
        summary_reasons.append("degraded=%r" % (doc.get("degraded"),))
    summary_ok = not summary_reasons
reasons.extend(summary_reasons)

if exit_code == 0:
    exit_status = "ok"
elif exit_code == 130:
    exit_status = "interrupted"
else:
    exit_status = "failed"
round_status = "ok" if not reasons else "invalid"
lifecycle = {
    "schema_version": "0.1",
    "round": os.path.basename(round_dir.rstrip(os.sep)),
    "agent_profile": "config/profiles/l2.yaml",
    "agent_steps": int(steps),
    "agent_alive_at_workload_end": alive,
    "agent_exit_code": exit_code,
    "exit_status": exit_status,
    "validate_decisions_exit_code": validate_rc,
    "summary_ok": summary_ok,
    "summary_reasons": summary_reasons,
    "round_status": round_status,
    "invalid_reasons": reasons,
}
with open(out, "w", encoding="utf-8") as f:
    json.dump(lifecycle, f, ensure_ascii=False, indent=2)
    f.write("\n")
if reasons:
    print("invalid: " + "; ".join(reasons))
else:
    print("ok")
PY
)"
  if [[ "$result" == "ok" ]]; then
    echo "  adaptive round ok: $round_dir (exit=0 validate=0)"
  else
    echo "  [warn] adaptive round $round_dir $result" >&2
  fi
}

cleanup_on_exit() {
  stop_adaptive_agent || true
  stop_owned_scheduler
}
trap cleanup_on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ---------- 固定变量 ----------
# 只在该进程内尽力设置；失败不静默，写入 fixed_vars.applied 供报告核对。
FIXED_APPLIED="true"
FIXED_NOTES=""
apply_fixed_vars() {
  if [[ "$SKIP_FIXED_VARS" -eq 1 ]]; then
    FIXED_APPLIED="false"
    FIXED_NOTES="skipped by --skip-fixed-vars"
    echo "  [warn] --skip-fixed-vars: governor/turbo 未设置，数据不可用于正式对比" >&2
    return 0
  fi

  # governor: 虚机常无 cpufreq，缺失时记录原因而非中断
  if command -v cpupower >/dev/null 2>&1; then
    if cpupower frequency-set -g performance >/dev/null 2>&1; then
      FIXED_NOTES="governor=performance"
    else
      FIXED_APPLIED="partial"
      FIXED_NOTES="governor unchanged (no cpufreq in this environment)"
      echo "  [warn] cpupower unavailable: no cpufreq interface (typical in VM)" >&2
    fi
  else
    FIXED_APPLIED="partial"
    FIXED_NOTES="cpupower not installed"
  fi

  # turbo: intel_pstate 的 no_turbo，1=关
  if [[ -w /sys/devices/system/cpu/intel_pstate/no_turbo ]]; then
    echo 1 > /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null \
      && FIXED_NOTES="$FIXED_NOTES; turbo=off" \
      || FIXED_NOTES="$FIXED_NOTES; turbo=unchanged"
  else
    FIXED_NOTES="$FIXED_NOTES; turbo=n/a"
  fi
}

echo "[1/3] 固定变量 (methodology §5)"
echo "  cpuset=$CPUSET  warmup=${WARMUP}s  steady=${DURATION}s"
if [[ -n "$SERVER_CPUS" ]]; then
  echo "  mixed split placement: redis-server=$SERVER_CPUS redis-benchmark=$CLIENT_CPUS sysbench/warmup=$CPUSET"
fi
apply_fixed_vars
echo "  applied=$FIXED_APPLIED ($FIXED_NOTES)"

if [[ "$ADAPTIVE" -eq 1 ]]; then
  SOCK="${ACE_POLICY_SOCK:-/run/ace/policy.sock}"
  if [[ -S "$SOCK" ]]; then
    echo "  adaptive=1, policy_service socket found: $SOCK"
  elif [[ "$MODE" == "real" ]]; then
    echo "E_POLICY: --adaptive requires policy_service at $SOCK" >&2
    exit 3
  else
    echo "  adaptive=1 (skeleton: socket $SOCK absent, not contacted)"
  fi
fi

# 基线 A/B 的内核状态检查与基线 B 固定策略所有权。
# A：sched_ext 必须 disabled 且无 owner；B：harness 启动并只停止自己记录 PID 的 POLICY。
if [[ "$ADAPTIVE" -eq 1 ]]; then
  TARGET_POLICY="adaptive"
elif [[ "$BASELINE" == "b" ]]; then
  TARGET_POLICY="$POLICY"
else
  TARGET_POLICY="disabled"
fi

if [[ "$MODE" == "real" ]]; then
  case "$BASELINE" in
    a)
      if [[ "$ADAPTIVE" -eq 0 ]]; then
        assert_baseline_a_ready || exit 3
        echo "  baseline=a sched_ext check passed (state=disabled, ops=none)"
      fi
      ;;
    b)
      if [[ "$ADAPTIVE" -eq 0 ]]; then
        start_baseline_b_scheduler || exit 3
      fi
      ;;
  esac
fi

echo "[2/3] workloads: latency / throughput / mixed, reps=$REPS"
echo "  每个 workload 一个结果目录（methodology §8）"
# throughput 是批次任务：预热只做一次（仅首轮传 --warmup），其余轮次传 0。
# 每轮都预热会让后几轮偏"热"、压低 IQR，形成假稳定。latency / mixed 每轮都预热。
ALL_OUT=()
DONE_WL=0     # 已完整跑完的 workload 数，只用于失败摘要里的"跑到第几个"
for WL in latency throughput mixed; do
  OUT="$(make_out_dir "$WL")"
  mkdir -p "$OUT/raw" "$OUT/parts"
  ALL_OUT+=("$OUT")
  echo
  echo "--- $WL -> $OUT"

  assert_baseline_state || exit 3
  "$PY" "$ROOT/eval/summarize.py" fingerprint \
    --out "$OUT/env-fingerprint.json" \
    --profile "$PROFILE" --baseline "$BASELINE" --reps "$REPS" --mode "$MODE" \
    --cpuset "$CPUSET" --server-cpus "$SERVER_CPUS" --client-cpus "$CLIENT_CPUS" \
    --policy "$POLICY_TAG" --target-policy "$TARGET_POLICY" --appendix "$APPENDIX"

  for REP in $(seq 1 "$REPS"); do
    assert_baseline_state || exit 3
    WL_WARMUP="$WARMUP"
    if [[ "$WL" == "throughput" && "$REP" -gt 1 ]]; then
      WL_WARMUP=0
    fi
    # fail-fast 是有意的：real 失败几乎都是系统性的（依赖没装、nginx 没起、wrk2 参数不对），
    # 跳过继续跑后面两个负载只会把白跑时间拉长，而缺一轮的数据本来就要重跑。
    # 但原来直接退出只留一个退出码，回终端后不知道停在哪、哪些目录已经产出了。
    # 下面只补一段 stderr 摘要，不改 fail-fast 语义、不重试、不跳过。
    ROUND_DIR=""
    if [[ "$ADAPTIVE" -eq 1 && "$MODE" == "real" ]]; then
      ROUND_DIR="$OUT/run-rep-${REP}-${WL}"
      AGENT_STEPS=$((WL_WARMUP + DURATION + 10))
      start_adaptive_agent "$ROUND_DIR" "$AGENT_STEPS"
    fi
    WL_RC=0
    WL_EXTRA=()
    if [[ "$WL" == "mixed" && -n "$SERVER_CPUS" ]]; then
      WL_EXTRA=(--server-cpus "$SERVER_CPUS" --client-cpus "$CLIENT_CPUS")
    fi
    bash "$ROOT/eval/workloads/$WL.sh" \
      --out "$OUT/parts/rep-${REP}.json" \
      --rep "$REP" --profile "$PROFILE" --baseline "$BASELINE" \
      --mode "$MODE" --duration "$DURATION" --warmup "$WL_WARMUP" \
      --cpuset "$CPUSET" "${WL_EXTRA[@]}" || WL_RC=$?
    if [[ "$WL_RC" -ne 0 ]]; then
      if [[ -n "${ADAPTIVE_PID:-}" ]]; then
        stop_adaptive_agent || true
      fi
      echo >&2
      echo "[fail] workload=$WL rep=$REP 退出码=$WL_RC" >&2
      echo "       本次已完成 $DONE_WL/3 个 workload（顺序 latency -> throughput -> mixed）" >&2
      echo "       失败这一轮没有写 parts/raw，不存在 measured=false 的占位记录；" >&2
      echo "       重跑前先看 $WL 目录下是否残留上一批的 raw/，避免混淆" >&2
      exit "$WL_RC"
    fi
    if [[ "$ADAPTIVE" -eq 1 && "$MODE" == "real" ]]; then
      AGENT_ALIVE=0
      if pid_is_alive "$ADAPTIVE_PID"; then
        AGENT_ALIVE=1
      fi
      stop_adaptive_agent
      AGENT_RC="$ADAPTIVE_STOP_RC"
      finalize_adaptive_round "$ROUND_DIR" "$AGENT_ALIVE" "$AGENT_STEPS" "$AGENT_RC"
    fi
    assert_baseline_state || exit 3
    "$PY" "$ROOT/eval/summarize.py" merge --dir "$OUT" --rep "$REP"
  done
  DONE_WL=$((DONE_WL + 1))

  echo "[3/3] summary + plots ($WL)"
  # docs/interface.md §6：自适应轮次需 degraded=false、failed=0 且 decisions.jsonl 通过 validate。
  # 每轮一份日志（run-rep-<N>-<workload>/）：全部通过传 0，任一失败传 1，一份都没有则不传，
  # 由汇总侧把 reportable 置 false 并标 reportable_unverified。
  DEC_ARG=()
  if [[ "$ADAPTIVE" -eq 1 ]]; then
    DEC_FILES=()
    for f in "$OUT"/run-rep-*/decisions.jsonl; do
      if [[ -f "$f" ]]; then
        DEC_FILES+=("$f")
      fi
    done
    if [[ ${#DEC_FILES[@]} -eq 0 ]]; then
      echo "  [warn] 未找到 run-rep-*/decisions.jsonl，本轮 reportable=false（未校验）" >&2
    else
      DEC_BAD=0
      for f in "${DEC_FILES[@]}"; do
        if ! "$PY" -m agent.cli validate decisions "$f" >/dev/null 2>&1; then
          DEC_BAD=1
        fi
      done
      DEC_ARG=(--decisions-valid "$DEC_BAD")
      if [[ "$DEC_BAD" -eq 1 ]]; then
        echo "  [warn] 有 decisions.jsonl 未通过 validate，reportable=false" >&2
      fi
    fi
  fi

  "$PY" "$ROOT/eval/summarize.py" summary --dir "$OUT" --reps "$REPS" \
    --adaptive "$ADAPTIVE" --cpuset "$CPUSET" \
    --server-cpus "$SERVER_CPUS" --client-cpus "$CLIENT_CPUS" \
    --fixed-applied "$FIXED_APPLIED" --fixed-notes "$FIXED_NOTES" \
    --workload "$WL" --appendix "$APPENDIX" "${DEC_ARG[@]}"
  "$PY" "$ROOT/eval/plots/make_plots.py" --dir "$OUT"
done

if [[ "$MODE" == "real" && "$ADAPTIVE" -eq 0 && "$BASELINE" == "b" ]]; then
  stop_baseline_b_scheduler || exit 3
fi

echo
echo "结果目录（每个 workload 一个）:"
for d in "${ALL_OUT[@]}"; do
  echo "  $d"
done
if [[ "$MODE" == "skeleton" ]]; then
  echo "状态: skeleton / measured=false - 全部为占位数据，不可写入报告"
else
  echo "状态: real - 请核对各目录 env-fingerprint.json 的 applied=$FIXED_APPLIED 后再引用数据"
  if [[ "$APPENDIX" -eq 1 ]]; then
    echo "状态: baseline=c appendix=true - 仅兼容性附录，不与 L2-bare 主数据合并"
  fi
fi
