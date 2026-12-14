#!/usr/bin/env bash
# 共享环境探测与运行辅助，被三套 workload 脚本 source。
# 依据: 团队仓 docs/methodology.md v0.1 第 5 节固定变量。

# 依赖检查: 缺失即失败退出，不降级、不伪造数据。
# 用法: require_cmd nginx wrk2
require_cmd() {
  local missing=()
  local c
  for c in "$@"; do
    command -v "$c" >/dev/null 2>&1 || missing+=("$c")
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "E_DEPENDENCY: missing command(s): ${missing[*]}" >&2
    echo "install hints: see eval/README-运行说明.md" >&2
    return 4
  fi
  return 0
}

# 绑核集合: 由 run_all.sh 通过 --cpuset 传入；缺省时退回全部逻辑 CPU。
# 禁止在此写死 0-15 —— 各机器核数不同（L3 数据机 32 逻辑 CPU，L2 虚机 8）。
resolve_cpuset() {
  local requested="${1:-}"
  if [[ -n "$requested" ]]; then
    echo "$requested"
    return 0
  fi
  local n
  n="$(nproc 2>/dev/null || echo 1)"
  if [[ "$n" -le 1 ]]; then
    echo "0"
  else
    echo "0-$((n - 1))"
  fi
}

# 记录 package 温度（散热降频是 60s 稳态的已知干扰项）。
# 无 sensors 时返回空字符串，不视为失败。
read_package_temp() {
  if command -v sensors >/dev/null 2>&1; then
    sensors 2>/dev/null | awk '/Package id 0/{for(i=1;i<=NF;i++) if($i ~ /^\+/) {gsub(/[+°C]/,"",$i); print $i; exit}}'
  fi
}

# 记录 CPU 利用率: 采样 /proc/stat 两个时刻。
# 用法: cpu_util_percent 1   -> 采样 1 秒后输出百分比
cpu_util_percent() {
  local iv="${1:-1}"
  local a b
  a=$(awk '/^cpu /{print $2+$3+$4, $5}' /proc/stat)
  sleep "$iv"
  b=$(awk '/^cpu /{print $2+$3+$4, $5}' /proc/stat)
  awk -v a="$a" -v b="$b" 'BEGIN{
    split(a,x," "); split(b,y," ");
    dt=(y[1]+y[2])-(x[1]+x[2]);
    if (dt<=0) {print 0; exit}
    busy=(y[1]-x[1]);
    printf "%.2f", busy*100/dt
  }'
}

# 记录上下文切换总数（混负载切换事件参考）。
read_ctx_switches() {
  awk '/^ctxt /{print $2}' /proc/stat
}
