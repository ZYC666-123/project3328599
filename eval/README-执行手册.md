# 评测线执行说明（L2-bare 数据机）

本文档用于在 L2-bare 数据机（openEuler 24.03-LTS-SP3 + 内核 6.12.119）上采集评测数据，
按团队仓 `docs/methodology.md` 为主数据唯一来源。按顺序执行即可，每步都有验证方法。
遇到报错先查 §10 报错对照表。
本文只引用 methodology 的章节号、不写版本号：团队每次升版都会重排章节，而本地副本的
版本号无法实时核实，写死版本号会随团队升版变成错误陈述。

`--profile` 取值与 methodology 的层级名同名：`l2-bare`（L2-bare 裸机数据机，本文档默认）、
`l2-vm`（L2-vm OVA 虚机）、`l1`（L1 Docker）。结果目录里的 `l2-bare` 段即该参数名，
不是旧版 L3 Ubuntu 附录环境。
旧值 `l3` 过渡期按 `l2-bare` 处理并告警；`l2` 不再接受（历史上同时指向虚机与裸机，
已于 2026-12-14 更名，见 §12）。

**数据去向**：采到的 `results/` 目录打包回传，用于报告中的性能对比章节。
**验收门槛**：见 §9，不满足门槛的数据需重跑。

---

## 环境适用性（数据层级说明）

本手册面向 **L2-bare 数据机**（openEuler 24.03-SP3 + 6.12.119 裸机）。若在没有 cpufreq 的虚机（如 VirtualBox）上跑，须在结果目录标注以下限制，此类数据**只作趋势对照，不进 L2-bare 主数据**：

| 项 | L2-bare 数据机要求 | 虚机实测（2026-12-10） |
|---|---|---|
| 逻辑核 | 32（P 核 0–15） | 8，只能绑 0–7 |
| 超线程 | 2 线程/核 | 1 线程/核 |
| governor | performance | 接口不存在 |
| no_turbo | 1 | 接口不存在 |
| 内核 | 6.12.119 | 6.12.119（满足） |

虚机上 `fixed_vars.applied` 恒为 `partial`，是环境限制（VirtualBox 不透传 cpufreq），不是设置失败。实测原始输出见 `docs/环境实测-虚机指纹.md`。

---

## 0. 执行前确认

```bash
uname -r                  # 期望 6.12.119
nproc                     # 逻辑核总数（只作记录；绑核不用它，见下一行）
lscpu | grep -E "Model name|^CPU\(s\)"   # 记录 CPU 型号
python3 eval/summarize.py cpuset         # 本机 P 核全集，绑核用的就是它
```

四项都记下来，回传时写进回执（§9）。内核不是 6.12.119 时先切内核，不要在别的内核上跑。

---

## 1. 依赖清单

| 依赖 | 用途 | 提供方式 |
|---|---|---|
| nginx | latency 负载的服务端 | apt |
| wrk2 | latency 负载的压测端（定速） | **源码编译**（apt 无此包） |
| sysbench | mixed 负载的 CPU 压力源 | apt |
| redis-server / redis-benchmark | mixed 负载的 I/O 压力源 | apt |
| build-essential / make / gcc | throughput 负载（编译任务） | apt |
| python3 | 采集与汇总脚本 | 系统自带 |
| matplotlib | 出图 | apt |
| sysstat（mpstat / iostat） | CPU 与 I/O 采样 | apt |
| cpupower | 设置 performance governor | apt（linux-tools-common） |
| 中文字体 | 图表标题中文显示 | apt（fonts-wqy-zenhei） |

---

## 2. 安装命令

```bash
sudo apt update

sudo apt install -y build-essential make gcc git jq bc \
                    nginx sysbench redis-server redis-tools \
                    sysstat linux-tools-common linux-tools-generic \
                    python3-matplotlib fonts-wqy-zenhei
```

`python3-matplotlib` 用 apt 版即可，不要用 pip 装（Ubuntu 26.04 的 pip 受 PEP 668 限制会报错）。

### 2.1 wrk2 源码编译

apt 源里只有 `wrk`，没有 `wrk2`。wrk2 是 wrk 的定速（`--rate`）分支，latency 负载必须用它。

```bash
cd /tmp
git clone https://github.com/giltene/wrk2.git
cd wrk2
make -j"$(nproc)"
sudo cp wrk /usr/local/bin/wrk2
wrk2 --help 2>&1 | head -n 3   # 显示 usage 即成功（该分支不支持 --version）
```

编译报 `openssl/ssl.h: No such file` 时先补依赖再重编：

```bash
sudo apt install -y libssl-dev zlib1g-dev
cd /tmp/wrk2 && make clean && make -j"$(nproc)"
```

---

## 3. 确认全部到位

```bash
for c in nginx wrk2 sysbench redis-server redis-benchmark mpstat iostat python3 cpupower jq bc; do
  printf '%-18s' "$c"
  command -v "$c" >/dev/null 2>&1 && echo OK || echo MISSING
done
python3 -c 'import matplotlib; print("matplotlib         OK", matplotlib.__version__)'
```

**必须全部 `OK` 才开始跑数据。** 出现 `MISSING` 回到 §2 补装，不要跳过。

---

## 4. 准备编译树（throughput 负载的前提）

`throughput` 负载执行固定源码树的并行编译，用来测 CPU 吞吐。默认路径
`/usr/src/ace-build-tree`，可用环境变量 `ACE_BUILD_TREE` 覆盖。

目录不存在时脚本报 `E_SRCTREE` 并退出，不会静默跳过。

生成标准编译树（**600 个 C 文件，16 核 `-j16` 约 10 秒编译耗时**）：

**一条命令（幂等：已是 600 就 SKIP 退出，不重写文件）**：

```bash
sudo bash /mnt/d/ace-make-tree.sh
```

脚本依次做：只删旧的 `unit_*.c` / `unit_*.o` / `Makefile`（不 `rm -rf` 整个目录，怕误删）→
重新生成 → `make -j$(nproc)` 编译验证 → `make clean` → 核对文件数。任一步失败即退出 2，
不会留下“看起来建好了”的半成品。目标数用 `ACE_TREE_UNITS` 覆盖，路径用 `ACE_BUILD_TREE`。

> 为什么是 600 而不是更少：2026-12-14 实测 200 个文件的树整轮编译只有 **3.03 秒**
> （见 `results/20261214-l3-ba-*/summary.json` 的 `throughput.duration_s`）。3 秒的
> 测量里 make 启动等固定开销约占 2%，5 次重复取 IQR 时噪声占比偏高。扩到 600 个
> 文件把单轮拉到约 10 秒，固定开销降到 1% 以下，中位数更稳。
>
> **N 一旦改动，`env-fingerprint.json` 的 `build_tree.source_sha256` 与 `files` 都会变**，
> 新旧数据不可混在一张表里比较。要改就在正式采集前一次改定。

下面是等价逻辑，离线环境或想逐行核对生成内容时用：

```bash
sudo mkdir -p /usr/src/ace-build-tree && cd /usr/src/ace-build-tree
sudo python3 - <<'EOF'
N = 600
for idx in range(N):
    parts = ['#include <stdio.h>', '#include <math.h>', '']
    for k in range(120):
        parts.append('double g%d_%d(double x) { volatile double s=0; '
                     'for(int i=0;i<200;i++) s += sin(x*i)*cos(x+i); return s; }' % (idx, k))
    parts.append('int main(void) { volatile double t=0;')
    for k in range(120):
        parts.append('  t += g%d_%d(t);' % (idx, k))
    parts.append('  printf("%f\\n", t); return 0; }')
    open('unit_%03d.c' % idx, 'w').write('\n'.join(parts) + '\n')

objs = ' '.join('unit_%03d.o' % i for i in range(N))
makefile = (
    'CC ?= gcc\n'
    'CFLAGS ?= -O0\n'
    'OBJS = ' + objs + '\n\n'
    'all: $(OBJS)\n\n'
    '%.o: %.c\n'
    '\t$(CC) $(CFLAGS) -c $< -o $@\n\n'
    'clean:\n'
    '\trm -f *.o\n'
)
open('Makefile', 'w').write(makefile)
EOF
sudo make -j"$(nproc)" && sudo make clean
```

两个参数不能改：

- `CFLAGS ?= -O0` 与函数体里的 `volatile`：去掉任何一个，编译器会把循环常量折叠，
  编译耗时掉到 1 秒以内，测量失去区分度。
- `Makefile` 只编译不链接：600 个文件各有 `main`，链接会报 `multiple definition`。

生成完确认一眼（两个都应输出 `600`）：

```bash
ls /usr/src/ace-build-tree/*.c | wc -l                              # 600
grep -o 'unit_[0-9]*\.o' /usr/src/ace-build-tree/Makefile | wc -l   # 600（OBJS 列表长度）
```

`ace-formal.sh` 的前置检查会核对 C 文件数是否为 600。不符时**默认 HOLD**（不跑测试），
并打印重建命令；加 `--rebuild-tree` 则自动调 `ace-make-tree.sh` 重建后再判断。

之所以不默认自动重建：树规模一变 `build_tree.source_sha256` 就变，重建等于**改变测量对象**，
需要人明确同意，不能让脚本顺手做掉。HOLD 只需 10 秒，代价远低于拿旧树跑出偏短的 `duration_s`。

---

## 5. 三段负载与产出指标

| 负载 | 组成 | 主要指标 | 反映什么 |
|---|---|---|---|
| latency | nginx + wrk2 定速 2500 rps | p50 / p99 / p999 微秒、`error_rate`（HTTP 非 2xx 占比）、`socket_timeout_count`、请求数 | 调度器对短任务响应性的影响 |
| throughput | `make -jN` 并行编译 | 编译总耗时、CPU 利用率（全机口径）、实际占用核数、jobs | 调度器对 CPU 吞吐的影响 |
| mixed | sysbench CPU + redis-benchmark 并发 | redis **GET** 的 p50、GET 每秒请求数、上下文切换数（覆盖全窗口） | 混合负载下的干扰与切换代价（窗口口径见下） |

三个 workload **各自独立成目录、各自跑 N 轮**（不是"每轮跑完整三段"），跨轮取中位数与 IQR。

两个字段的口径必须写清，否则会被读错：

- `throughput.cpu_util` 是 **system-wide** 口径（分母是 `/proc/stat` 全系统 jiffies）。绑 16 核跑
  32 逻辑 CPU 的机器，理论上限约 50%，**不是"只用了半个 CPU"**。真正的进程树并行度看
  `cpu_busy_cores`（子进程 CPU 秒 ÷ 墙钟秒），该值接近绑核数才说明压满了。
  口径标记存放在 `summary.json` 的 `metric_labels` 里（`throughput.cpu_util_scope = "system-wide"`）。
- `throughput.jobs` 取 **cpuset 的核数**（绑 16 核即 `-j16`），不取全机核数。绑 16 核却 `-j32`
  是 2 倍超订，编译时长会混入调度争抢开销，而这份开销本身随调度器变化，等于把被测对象
  混进了负载定义。
- `latency.error_rate` = **HTTP 非 2xx 响应占比**（`non2xx / requests`）；wrk2 的 `requests`
  已包含非 2xx，不得把 `non2xx` 再加进分母。旧字段 `timeout_rate` 已移除。
- `latency.socket_timeout_count` 解析自 wrk2 的 `Socket errors: connect N, read N, write N, timeout N` 行，
  只取 `timeout` 数；没有该行时为 0。正式验收要求为 0，非 0 该轮作废并排查。
- `latency.p50_us` / `p99_us` / `p999_us` 是**按 `TotalCount` 在相邻采样点间线性插值**得到的
  点估计。原因：wrk2 的 `Detailed Percentile spectrum` 分位点不等距（步长逐段减半），
  0.99 / 0.999 通常不落在输出点上，相邻两点是谁取决于 wrk2 版本与 `ticksPerHalfDistance`。
  若直接取"第一个 ≥ 目标分位的那一行"，得到的是**上界估计**，偏高幅度取决于尾部斜率——
  而基线 A 与各策略的尾部斜率不同，这个偏差事后拆不出来，只能污染 A/B 差值。
  改动只在"未命中采样点"时生效：目标恰好等于某个分位时结果与旧实现完全一致。
  **该值不是"该分位以下的最大延迟"**，报告里不要那样描述。
- **wrk2 校准窗口**：wrk2 在前约 10.04 s（`CALIBRATE_DELAY_MS=10000` + 每线程连接错峰
  5 ms）触发 `calibrate()` 并清空延迟直方图；`-d 60` 的 `p50/p99/p999` 来自校准后约 50 s
  的 `Recorded Latency` 样本，`requests` / `error_rate` / `socket_timeout_count` 覆盖约
  60 s 请求。`Total count` 小于 `requests` 是校准清零，不是丢样本；详见 methodology §4.6。

**`mixed` 有三个不等长的窗口，报告里必须分开写**（此前文档写成"mixed 也是预热 10 s + 稳态
60 s"，这句不成立，已按实现更正）：

| 符号 | 取值 | 由谁决定 |
|---|---|---|
| `T_sb` | `--duration`（默认 60 s） | `sysbench cpu --time` |
| `T_r` | `2e6 / redis_rps` | `redis-benchmark -n 1000000 -t set,get`：`-n` 是**每个测试项**各 1M 次，两项合计 2M |
| 重叠段 | `min(T_sb, T_r)` | 只有这一段两个负载同时在跑 |

- `redis_p50_us` / `throughput_eps` 只覆盖 redis 那一段（`T_r`）。redis **没有预热**——预热
  只跑 sysbench 单负载，所以这两个值取自"并发刚开始、redis 还冷"的前几秒到几十秒。
- `ctx_switch_count` 覆盖整个 `T_sb`，其中 `T_sb - T_r` 段是 sysbench 单负载。redis 退出
  那一刻**没有 ctxt 采样点**（只有 start 与 sysbench 结束两处），所以重叠段的 ctxt 增量
  拿不到，事后也无法从总数里拆出来。
- `T_r` 是 redis 吞吐的函数，也就是被测调度器的函数：调度器更差 → rps 更低 → `T_r` 更长
  → ctx 里双负载段占比变大。**因此 `ctx_switch_count` 只能作趋势参考，不能当"混合负载干扰
  代价"的精确度量。** 改成固定窗口（redis 循环跑满 `duration`）属口径变更，待团队确认，
  本轮未改。
- `redis_p50_us` / `throughput_eps` 记录的是 **GET**：`-t set,get` 里 SET 的 1M 次不进入指标。
  `redis-benchmark -q` 只输出 p50，拿不到 p99，字段名如实标注。SET 的数值会打到 stderr
  供交叉核对——若 SET 明显慢于 GET，说明写入路径才是瓶颈，报告不能只写 GET。
- 解析按 `SET:` / `GET:` 前缀分别取值，**不再按行序取最后一行**。缺 GET 行即 `E_PARSE`
  退出，不会静默把 SET 的数值记成 GET。

---

## 6. 固定变量（每次跑测前必须）

methodology 要求：performance governor、关 turbo、绑 P 核。时长按负载类型区分（§5 于 2026-12-14 修订）：

| 负载 | 时长口径 |
|---|---|
| latency | 每轮预热 10 s + 稳态 60 s（wrk2 定速，跑满 60 s 请求；延迟直方图校准后约 50 s，见 methodology §4.6） |
| mixed | sysbench 预热 10 s（单负载）+ 稳态 60 s；**redis 由 `-n` 决定时长、且无预热**，两者重叠段见 §5 的窗口口径 |
| throughput | 批次任务，`make clean` 起算到编译结束；1 次预热 + 5 次正式 |

throughput 不补睡凑 60 s；`run_all.sh` 只在第 1 轮给它预热，其余轮次 `--warmup 0`，避免后几轮偏热压低 IQR。

```bash
sudo cpupower frequency-set -g performance

# Intel 机器关 turbo；AMD 无此节点，跳过即可
echo 1 | sudo tee /sys/devices/system/cpu/intel_pstate/no_turbo
```

`run_all.sh` 会自行尝试设置这两项，并写进 `env-fingerprint.json` 的 `fixed_vars.applied`。
**若最终结果是 `applied=partial`，先查 §10 再跑，不要带着 partial 跑正式数据。**

### 绑核

**`0-15` 是 B 开发机（i9-14900HX，8P×HT + 16E）的实测值，不是通用常量。**
methodology §2 写的是"本机实验统一使用 P 核全集 `0-15`"，换机器必须自己跑拓扑命令确定
P 核全集。绑到 E 核或错误核上，`duration_s` / `cpu_util` / `p99` 全部失真，
而且**事后无法从数据本身看出错在哪**。

不指定 `--cpuset` 时脚本按本机拓扑自动探测，判定顺序（前者优先）：

1. `/sys/devices/cpu_core/cpus` —— Intel hybrid PMU 暴露的 P 核列表，最权威
2. `cpufreq/cpuinfo_max_freq` 分簇 —— 取最高频簇（容差 5%）
3. `lscpu -e` 的 MAXMHZ 分簇 —— cpufreq 不可用时的兜底
4. 以上都取不到 —— 兜底绑**全部核（含 E 核）**，同时在 stderr 明确提示，指纹里记
   `cpuset_source=all_cpus_fallback`、`cpuset_proof.note` 标注"若本机为大小核则不可用"

第 4 条**不是可接受的结局**，只是"不让脚本跑不起来"的兜底：在大小核机器上它等于绑错了核，
指标会被 E 核拉偏且事后无法从数据本身看出。所以脚本会打印
`[warn] 未取到 P/E 拓扑证据，已兜底绑全部核 …（含 E 核）`，
看到这条就先去确认 P 核全集、再用 `--cpuset` 重跑，不要直接拿这批数据写报告。

单独查看本机结论与证据：

```bash
python3 eval/summarize.py cpuset                  # 第一行即 taskset 可用的 cpuset
python3 eval/summarize.py cpuset --json           # 含来源、频率分簇、P/E 列表
python3 eval/summarize.py cpuset --expect 0-15    # 与本机实测不符时退出码 4
```

`env-fingerprint.json` 会写入 `cpuset_proof` / `cpuset_source` /
`cpuset_matches_detected`，报告可以直接引用"这 N 个核是怎么定出来的"。
验收第 3 条据此判断，**不再比对字面 `0-15`**。

#### mixed 正式分核布局（2026-12-21 起）

正式 mixed（A / B / adaptive 都适用）采用：**Redis 服务端 0–7、redis-benchmark 8–15、sysbench/预热/nginx 仍 0–15**。两组必须不相交、无共享 SMT 兄弟且都在 P 核 `--cpuset` 内；换机先按现场拓扑确认，不能直接照抄。

先让 Redis 服务端实际亲和到 `0-7`（服务重启后要重做；想持久化可给 redis-server 加 systemd drop-in `CPUAffinity=0-7`）：

```bash
sudo systemctl start nginx redis-server
RPID="$(systemctl show -p MainPID --value redis-server)"
for tid in /proc/"$RPID"/task/*; do sudo taskset -pc 0-7 "${tid##*/}"; done
grep -H Cpus_allowed_list /proc/"$RPID"/task/*/status   # 每个线程都应为 0-7
```

`run_all.sh` 会在跑任何 workload 前校验分核拓扑；real 模式还会通过 Redis `INFO server` 校验 `redis-server` 所有线程的 `Cpus_allowed_list`，不匹配直接退出 4，不会等到 mixed 才失败。`taskset -pc <PID>` 只改主线程亲和，必须按上面循环覆盖 `/proc/$RPID/task/*` 的所有 TID（或通过 systemd 在启动前设 CPUAffinity）。

已核实拓扑、需要手工覆盖时用环境变量：

```bash
ACE_CPUSET=0-15 bash /mnt/d/ace-formal.sh a 5    # 会打印"未做拓扑校验"
```

---

## 7. 开始采数

### 7.1 裸机最短路径（推荐）

`/mnt/d/ace-formal.sh` 已把前置检查、服务幂等拉起、固定变量、验收串起来。开机后只需要：

```bash
mount -t ntfs3 -o rw /dev/nvme0n1p4 /mnt/d     # 已挂载可跳过
sudo bash /mnt/d/ace-make-tree.sh               # 幂等：已是 600 会 SKIP
bash /mnt/d/ace-formal.sh a 1                   # 先 1 轮试水，约 3 分钟
bash /mnt/d/ace-formal.sh a 5                   # 试水通过再跑正式 5 轮，约 13 分钟
```

> **2026-12-21 分核布局提醒**：正式 mixed 需 `run_all.sh` 带 `--server-cpus 0-7 --client-cpus 8-15`，且 Redis 服务端所有线程先绑到 `0-7`（见上方 mixed 正式分核布局）。如果 `/mnt/d/ace-formal.sh` 还没把这两个参数透传给 `run_all.sh`，先更新该脚本，或直接按 §7.2 手工命令执行；省略参数会退回旧的单 cpuset 口径，不能作为正式 mixed 数据。

树规模不符时脚本会 HOLD 并打印重建命令；不想手工跑第 2 行，可改成
`bash /mnt/d/ace-formal.sh a 5 --rebuild-tree` 让它自己重建。

**试水目录的命名与正式数据没有区别**，只有 `summary.json` 里的 `reps_found` 能区分。
归档前按 `reps_found=1` 排除，或跑完立刻给目录名加 `-smoke` 后缀。脚本在 `reps < 5`
时会主动打印这条提醒。

### 7.2 手工逐条跑（不走 ace-formal.sh）

先启动服务：

```bash
sudo systemctl start nginx redis-server
sudo systemctl is-active nginx redis-server     # 两行都应为 active
```

三条基线与自适应依次跑，每档 5 轮：

```bash
cd <仓库目录>

# 不写 --cpuset 时按本机拓扑自动探测 P 核全集（见 §6 绑核）。
# 若本机 P 核恰好是 0-15，等价于显式 --cpuset 0-15；不同则自动用实测值。

# mixed 分核参数（L2-bare 当前确认值；换机先核对本机拓扑）
SPLIT=(--server-cpus 0-7 --client-cpus 8-15)

# 基线 A：原生 EEVDF（主结论基准）
# harness 启动前检查 sched_ext state=disabled 且无 owner，否则退出 3
./eval/run_all.sh --profile l2-bare --baseline a --mode real --reps 5 "${SPLIT[@]}"

# 基线 B：固定单策略（harness 自动启动 scx_rusty 并只停止自己持有的 PID）
# 不手工 `sudo scx_rusty &`，不 `pkill`；需要 root/加载权限以及 PATH 或 SCX_BIN_DIR 中有 scx_rusty
sudo env SCX_BIN_DIR="${SCX_BIN_DIR:-}" ./eval/run_all.sh   --profile l2-bare --baseline b --mode real --reps 5 "${SPLIT[@]}"

# 基线 C：openEuler 原生 6.6 EEVDF（仅 L2-stock/6.6 VM 兼容性附录；非 6.6 内核退出 3）
# 6.6 裸机用 --profile l2-bare；6.6 虚机用 --profile l2-vm
./eval/run_all.sh --profile l2-bare --baseline c --mode real --reps 5 "${SPLIT[@]}"

# 自适应策略（第四条被测对象，需 policy_service 已监听 /run/ace/policy.sock）
./eval/run_all.sh --profile l2-bare --baseline b --adaptive --mode real --reps 5 "${SPLIT[@]}"
```

基线 C 的 6.6 只作兼容性对照，不进主结论；real 模式要求内核为 6.6，否则退出 3。结果目录段为 `c-6.6-eevdf-appendix`，`env-fingerprint.json` 与 `summary.json` 标记 `appendix=true`，不得与 L2-bare 主数据合并；若只能在虚机跑，还须标注「VM 兼容对照」，不得与 L2-bare 绝对值直接比较。`--adaptive` 是独立开关，不是第四条 `--baseline` 档位。

`--adaptive` 行为：real 模式下 harness 在每个 workload×rep 前启动 `python3 -m agent.cli run --profile config/profiles/l2.yaml --interval 1 --log "$OUT/run-rep-<N>-<workload>/decisions.jsonl" --quiet`（只传 `--log`，不传 `--steps`）。workload 运行结束时检查 Agent 仍存活，随后 `kill -TERM` + `wait`：退出码 0=正常、130=interrupted、其他=failed（保留 `agent.stderr.log`）。再执行 `validate decisions` 并由 `eval/adaptive_lifecycle.py` 检查摘要：`data_quality.requested_windows == null`（计划停止）、`observed_windows`/`usable_windows` 为正且相对实际 `windows` 覆盖率不低于 0.80、`reportable == true`、`failed == 0`、`degraded == false`；任一项不满足写入 `lifecycle.json` 标记该轮 invalid，不得进入均值。异常早退（存活检查失败、非零退出码）、validate 失败或观测缺失仍判 invalid。trap 异常退出会向自建 Agent 发 SIGTERM，不留进程。skeleton 模式只检查 socket，不启动 Agent。

单档预计耗时：latency 与 mixed 各 `10s 预热 + 60s 稳态`，throughput 每轮约 3 s（含首轮预热，随源码树规模变化），5 轮合计约 12 分钟；四档合计约 50 分钟。

跑测期间不要做其他重负载操作（不要开浏览器、不要同时编译、不要下载），否则数据作废。

---

## 8. 产物说明

```
results/<YYYYMMDD-HHMMSS>-<profile>-<workload>-<policy-or-adaptive>/
├── env-fingerprint.json     环境指纹（内核、CPU 型号、绑核、固定变量是否生效）
├── raw/rep-<N>.json         单轮该 workload 的原始数据（5 轮即 5 份）
├── parts/rep-<N>.json       该轮 workload 发射器的原始输出（raw 的上游，保留备查）
├── run-rep-<N>-<workload>/  仅 adaptive real：该轮 Agent 证据（汇总按 `run-*` 扫描，兼容旧 `run-01`/`run-rep-<N>`）
│   ├── decisions.jsonl      该轮决策日志（validate decisions 校验）
│   ├── agent-summary.json   该轮运行摘要（schema 0.2，含 data_quality）
│   ├── lifecycle.json       Agent 存活/退出码/validate/摘要门禁；round_status=ok|invalid
│   ├── agent.stdout.log     Agent 标准输出
│   ├── agent.stderr.log     Agent 标准错误（failed 时保留排查）
│   └── validate.log         validate decisions 输出
├── summary.json             跨轮汇总（中位数 + IQR + agent_rounds 等）
└── *.png                    该 workload 的图
```

**一次 `run_all.sh` 产出 3 个目录**（延迟 / 吞吐 / 混合各一个），不是 1 个。
每个目录自带 `env-fingerprint.json`，三个 workload 的指纹应一致；不一致说明中途环境变了。
adaptive 的 invalid 轮次列入 `agent_invalid_rounds` 并通过 `reps_excluded_invalid` 从均值与 Agent 聚合中排除；`agent_rounds_valid` 只计可并入轮次。

目录名最后一段 `<policy-or-adaptive>` 同时标明基线：

| 基线 | 目录段 | 说明 |
|---|---|---|
| A | `a-eevdf` | sched_ext 不加载（原生 EEVDF） |
| B | `b-<policy>` | 固定单策略，默认 `b-scx_rusty`，可用 `--policy` 改 |
| C | `c-6.6-eevdf-appendix` | openEuler 6.6 默认内核（仅附录，summary/fingerprint 标 `appendix=true`） |
| adaptive | `adaptive` | 加 `--adaptive` 时为该值 |

---

## 9. 回传与验收

### 9.1 回传前自查

```bash
# 每个 workload 一个结果目录：把 WL 依次换成 latency / throughput / mixed 各查一遍
WL=throughput
D=$(ls -d results/2026*-l2-bare-*-${WL}-* | tail -1)
echo "结果目录: $D"

# 1. 环境指纹（在 env-fingerprint.json）
python3 -c "
import json
d = json.load(open('$D/env-fingerprint.json'))
print('kernel       =', d.get('kernel'))
print('distro       =', d.get('distro'))
print('cpuset       =', d.get('cpuset'))
print('cpu_governor =', d.get('cpu_governor'))
print('cpu_turbo    =', d.get('cpu_turbo'))
print('sched_ext    =', d.get('sched_ext_state'))
"

# 2. 固定变量是否真的生效（在 summary.json）
python3 -c "
import json
d = json.load(open('$D/summary.json'))
print('fixed_vars.applied =', d.get('fixed_vars', {}).get('applied'))
print('fixed_vars.notes   =', d.get('fixed_vars', {}).get('notes'))
"

# 3. 数据是否真实测出（在 summary.json）
python3 -c "
import json
d = json.load(open('$D/summary.json'))
print('measured =', d.get('measured'))
print('status   =', d.get('status'))
print('reps     =', d.get('reps_found'), '/', d.get('reps_expected'))
"
```

两个文件的分工：`env-fingerprint.json` 记录**机器是什么样**，`summary.json` 记录**这次跑成什么样**。
验收时两个都要看。

### 9.2 环境是否变过：四个增量字段

内核版本与 gcc 版本相同，不代表两次开机之间环境没变。下列四组字段记录"会改变结果、
但不在固定变量里"的东西（均为此前缺失、2026-12-14 补上）：

| 字段 | 取值来源 | 变了会让什么失真 |
|---|---|---|
| `kernel_cmdline` | `/proc/cmdline` | `isolcpus=` / `nosmt` / `maxcpus=` 会改变可用 CPU 集合，绑核口径随之失效 |
| `tool_versions` | nginx / wrk2 / redis-server / redis-benchmark / sysbench / make / cpupower 各取版本首行；wrk2 记为 banner + **真实二进制** `sha256:<前12位>`（跳过 PATH 上的诊断包装脚本，可用 `ACE_WRK2_BIN` 指定） | 压测工具换版本，A/B 差值可能来自工具而非调度器 |
| `nginx_config` | 优先对运行中 nginx master 的 `-c` 配置执行 `nginx -T -c`，否则默认 `nginx -T`；取 `worker_processes` + 展开全文 sha256，并记录 `config_path` | `auto` 会按 CPU 数起 worker，直接改变服务端并发与 p99；记录私有配置才能证明实际生效配置 |
| `system_state` | `systemctl is-active irqbalance` / `tuned-adm active` / THP 生效值 | 中断搬移、CPUfreq/EPP 改写、大页策略，都会给延迟尾部加一个说不清的分量 |

```bash
python3 -c "
import json
d = json.load(open('\$D/env-fingerprint.json'))
print('cmdline =', d.get('kernel_cmdline'))
print('tools   =', d.get('tool_versions'))
print('nginx   =', d.get('nginx_config'))
print('state   =', d.get('system_state'))
"
```

`scx_version` 按 `SCX_BIN_DIR/<target_policy>` 或 PATH 解析调度器二进制，不再把已安装的 `scx_rusty` 记成 `not-installed`；同组新增 `scx_binary`（真实路径 + 完整 sha256）。

`system_state` 三项若为 `irqbalance=active`、THP=`always` 或 performance 系 tuned profile，
`ace-formal.sh` 前置检查会打 `WARN` 但**不中断采集**——停服务属于改变测量条件，
仍需团队确认是否统一关闭（当前只记录状态，未修复）。

# 4. 构建可复现证据（在 env-fingerprint.json）

```bash
python3 -c "
import json
d = json.load(open('$D/env-fingerprint.json'))
print('gcc_version =', d.get('gcc_version'))
print('build_tree  =', d.get('build_tree'))
pc = d.get('p_core_proof') or {}
print('lscpu -e    =', (pc.get('lscpu_e') or [])[:4])
print('cpuset_cores=', d.get('cpuset'))
"
```

# 5. 编译耗时分布（在 summary.json）

```bash
python3 -c "
import json
d = json.load(open('$D/summary.json'))
m = d['metrics'].get('throughput.duration_s', {})
print('median =', m.get('median'), ' iqr =', m.get('iqr'))
print('values =', m.get('values'))
"
```

判定：中位数 <1 s 或 IQR/中位数 >10% 时，先扩大源码树或调整 N 后重跑，不改计时方式、不补睡。

### 9.2 验收门槛

数据必须同时满足以下 6 条，缺一条打回重跑：

| # | 条件 | 查哪个文件 | 不满足说明什么 |
|---|---|---|---|
| 1 | `env-fingerprint.json` 存在且 `kernel` 非空 | fingerprint | 缺少环境记录，数据无法归因 |
| 2 | `kernel` = `6.12.119` | fingerprint | 跑错内核，环境不对 |
| 3 | `cpuset` = 本机 P 核全集，且 `cpuset_matches_detected=true` | fingerprint | 没绑 P 核会被 E 核拉低；照抄 B 机的 0-15 会与本机探测不符 |
| 3a | 采用分核时 `mixed_placement` 与现场 `server/client/sysbench` 一致 | fingerprint / summary | Redis 服务端未绑到 server 组或跨目录配置漂移，mixed 口径不成立 |
| 4 | `fixed_vars.applied` = `true` | summary | governor / turbo 没设上，数据不可比 |
| 5 | `reps_found` = `reps_expected` = 5 | summary | 轮次不全，中位数不可靠 |
| 6 | `measured` = `true` 且 `status` = `measured` | summary | 数据是占位或未测出 |

`applied` 为 `partial` 时，`fixed_vars.notes` 会写明原因（例如 `no cpufreq interface`）。
先按 §10 排查；确实改不了的，回执里注明，**不要手工修改 JSON**。

### 9.3 打包回传

压缩包名与结果目录中的 `l2-bare` 沿用 `--profile l2-bare` 参数名，对应 L2-bare 数据机。

```bash
tar czf "ace-l2-bare-$(date +%Y%m%d).tar.gz" results/2026*-l2-bare-*/
sha256sum "ace-l2-bare-$(date +%Y%m%d).tar.gz"
```

回执需包含：

1. 压缩包与 SHA256 校验值
2. §0 记录的内核版本、核数、CPU 型号
3. §9.2 五项验收条件的实际值
4. 跑测期间是否做过其他重负载操作（如无，写「无」）

---

## 10. 报错对照表

| 报错 | 归类 | 原因与处理 |
|---|---|---|
| `E_DEPENDENCY: missing wrk2` | 依赖 | wrk2 没装到 PATH。重做 §2.1，确认 `cp` 到 `/usr/local/bin/wrk2` |
| `E_NGINX: 127.0.0.1:80 not reachable` | 服务 | nginx 没起。`sudo systemctl start nginx` |
| `E_REDIS: 127.0.0.1:6379 not reachable` | 服务 | redis 没起。`sudo systemctl start redis-server` |
| `E_REDIS_AFFINITY: ... affinity mismatch` | 服务 | mixed 分核模式下 redis-server 有线程亲和不是 `--server-cpus`。按 §6 对 `/proc/$RPID/task/*` 全部 TID 用 `taskset -pc` 绑定后重跑 |
| `E_PLACEMENT: ...` | 参数 | 分核参数缺一、重叠、越出 `--cpuset` 或共享 SMT 兄弟。按 §6 核对拓扑后修正 |
| `E_SRCTREE` | 前置 | 编译树不存在。做 §4 |
| `E_PARSE: cannot find latency percentiles` | 解析 | wrk2 版本不符预期。核对 `wrk2` 二进制 `sha256` 与构建记录，必要时按 §2.1 重编 |
| `E_PARSE: cannot parse redis-benchmark output` | 解析 | redis 版本不符预期。`redis-benchmark --version` 记录版本后反馈 |
| `E_POLICY: --adaptive requires policy_service` | 前置 | 自适应跑测需要 policy socket。确认服务已启动，或去掉 `--adaptive` |
| `invalid --profile` | 参数 | 只接受 `l1` / `l2-bare` / `l2-vm`，裸机数据机用 `l2-bare`。旧值 `l3` 可用但告警；`l2` 不再接受 |
| `E_PROFILE: --profile ... 与本机形态不符` | 参数 | profile 标签与本机 `virtualization` 不一致。裸机应为 `none`；在 VM 内须用 `l2-vm` |
| `applied=partial` | 环境 | governor/turbo 没设上。先 `sudo cpupower frequency-set -g performance` 手工设置再重跑 |
| `nvidia`/`nouveau` 相关警告 | 忽略 | 与本次测量无关 |

报错先归类（依赖 / 服务 / 前置 / 解析 / 参数 / 环境），再看处理列。
`E_PARSE` 类不要凭经验改脚本里的正则，先记录工具版本反馈。

---

## 11. 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功 |
| 2 | 参数错误 |
| 3 | real 模式依赖缺失（profile 与机器形态不符、adaptive 缺 policy socket） |
| 4 | 负载依赖缺失 / 编译源树不存在（`E_DEPENDENCY`、`E_SRCTREE`） |
| 5 | 负载执行失败（warmup / build / clean / wrk2 / redis / sysbench） |
| 6 | 负载输出解析失败（`E_PARSE`，工具版本与预期不符） |

**固定变量设置失败不占用退出码**：`apply_fixed_vars` 只把 `fixed_vars.applied` 降级为
`partial` 并继续（虚机无 cpufreq 就属于这种情况），脚本不会因此中断。

**`mode=real` 单项负载失败时的真实行为**（与 skeleton 完全相反，必须看清）：

- **立即终止整批**，以该负载的退出码退出（4 / 5 / 6）。**没有重试、没有跳过**——
  real 失败几乎都是系统性的（依赖没装、nginx 没起、wrk2 参数不对），继续跑后面两个
  负载只会把白跑时间拉长，而缺一轮的数据本来就要重跑。
- **这一轮不写 `parts/rep-N.json`，也不写 `raw/rep-N.json`**。`_emit.py` 在 runner
  非零返回时直接 `return rc`，一个字节都不落盘。所以**不存在"失败但留下 `measured=false`
  记录"的中间态**——事后去找那个文件是找不到的，只有一个退出码。
- 失败时 `run_all.sh` 会打印 `[fail] workload=<wl> rep=<N> 退出码=<rc>` 以及
  "本次已完成 X/3 个 workload"，用它定位停在哪、哪些目录已经产出。

`skeleton` 模式不执行任何负载，它的 `measured=false` 是**占位标记**，不代表失败。

---

## 12. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-12-13 | 口径更新至团队仓 methodology v0.2：主数据改为 L2-bare，补基线 C，`--profile l3` 说明 |
| 2026-12-14 | `--profile` 取值改为与 v0.2 层级名同名：`l2-bare` / `l2-vm` / `l1`。旧值 `l3` 按 `l2-bare` 处理并告警，`l2` 不再接受。real 模式新增 profile 与 `virtualization` 一致性校验（`E_PROFILE`）。变更前的结果目录（如 `results/20261214-l3-ba-*`）与压缩包 `ace-l3-*.tar.gz` 保留原参数名，不追溯改名 |
| 2026-12-14 | 对齐 methodology §5 修订：throughput 改为批次计时、1 次预热 + 5 次正式（`run_all.sh` 仅首轮预热），`cpu_util` 标注 system-wide 并新增 `cpu_busy_cores` / `cpuset_cores` / `total_cores`；fingerprint 新增 `gcc_version`、`build_tree`、`p_core_proof` |
| 2026-12-14 | 结果目录改为 methodology v0.3 §8 布局：**每个 workload 一个目录** `results/<date>-<profile>-<workload>-<policy-or-adaptive>/`，一次 run_all 产出 3 个目录；`raw/rep-<N>.json` 只含该 workload（不再三段合并）；新增 `--policy` 参数；adaptive 轮次的证据固定落 `run-rep-<N>/{decisions.jsonl,agent-summary.json}`；`summary.json` 新增 `workload` / `agent_rounds` / `agent_reportable` / `agent_invalid_rounds` / `agent_round_details`；文档里不存在的 `summary.csv` 已删除 |
| 2026-12-14 | 编译树 200 → **600 个 C 文件**（200 的树实测单轮仅 3.03 s，固定开销占 2%）；`throughput` 的 `jobs` 改为取 **cpuset 核数**（原取全机 32 核，绑 16 核时属 2× 超订）。配套新增 `ace-make-tree.sh` 幂等重建脚本，`ace-formal.sh` 增 `--rebuild-tree`，§4 补一条命令入口、§7 拆出裸机最短路径 |
| 2026-12-14 21:25 | 文案一致性修正（不改执行路径）：`--cpuset` 帮助与头部注释去掉"按 nproc 取全核"的旧口径；退出码表按真实出口重写（4 = 负载依赖/源树，固定变量失败不占码，补 6 = 解析失败）；methodology 引用改为只写章节号、不写版本号；参数行与产物清单补全（`*.png`、`-h/--help`）；`.gitignore` 范围表述纠正；`_env.sh` 中无调用方的 `resolve_cpuset()` 删除 |
| 2026-12-14 21:46 | 修正"兜底绑全核"静默通过：`summarize.py cpuset` 在无 P/E 证据时**正常返回**全核，原先 `run_all.sh` 只在"探测返回空"才告警，导致大小核机器上会静默绑 E 核。改为一次 `--json` 同时取 `cpuset`+`source`，`source=all_cpus_fallback` 时打印 `[warn] 未取到 P/E 拓扑证据…`，取不到输出另记 `nproc_fallback` 并告警（**新增 stderr 提示，不改数据格式**）；help 与 §6 第 4 条同步改写。`summary.json` 指标分流注释按 skeleton 实况更正（全 `None` 时口径标记以空桶留在 `metrics`、`metric_labels` 为 `{}`） |
| 2026-12-14 22:05 | **改度量口径（A 未跑，三套数据同算法）**：`latency` 的 p99/p999 从"取第一个 ≥ 目标分位的整行"（上界估计，偏高幅度随尾部斜率变化，A/B 不可拆）改为**按 `TotalCount` 在相邻采样点间线性插值**；命中采样点时结果与旧实现完全一致。p50/p99/p999 任一缺失即报 `E_PARSE`（原先只校验 p50，p99/p999 缺失仍写 `measured=true`，验收只看 measured 会放行）。`_emit.py` 的 real 路径新增**指标键与 `METRIC_FIELDS` 强制比对**（不一致返 6）；`E_RUNNER` 返回码 3 → **4**（3 的语义是 profile/形态不符，runner 丢失属依赖缺失）。`run_all.sh` 失败时补 `[fail] workload/rep/退出码 + 已完成 X/3` 摘要，**fail-fast 语义不变**。README §11 按 real 的真实行为改写（原句承诺"记为 measured=false"，而 `_emit.py` 失败时不落盘） |
| 2026-12-14 22:30 | `mixed` 按其真实行为改写（**不改指标键、不改产物格式**）：① 文档原写"mixed 也是预热 10 s + 稳态 60 s"，实际 redis 半边无预热、时长由 `-n` 决定，改为 §5 的三窗口对照表（`T_sb` / `T_r` / 重叠段），并写明 `ctx_switch_count` 覆盖全窗口、含 sysbench 单负载段、重叠段无采样点因而不可拆分，只能作趋势参考；② `redis-benchmark -n` 是**每测试项**次数（`-t set,get` 合计 2M），此前按 1M 理解；③ 解析器改为按 `SET:`/`GET:` 前缀分别取值，**缺 GET 行即 `E_PARSE`**（原实现取最后一行，GET 缺失或 `p50=-nan` 时会静默把 SET 数值记成 GET），SET 数值打到 stderr 供交叉核对；④ 删除 docstring 里非 `-q` 真实格式的示例行，`mixed.sh` 头注释的"p99"改为 p50。固定窗口与 SET/GET 分字段属口径变更，待团队确认 |
| 2026-12-14 23:30 | 环境与时间证据补全（**不改指标键、不改产物格式、schema_version 仍 0.2**）：① `_emit.py` 的 `started_at` 改为在 runner 启动**之前**取时刻（旧实现写在 payload 字面量里，而 payload 在负载跑完后才构造，记的其实是结束时间），新增 `finished_at` 与 `elapsed_wall_s`；skeleton 占位同步补两键（`null`）。② 指纹新增四组增量字段：`kernel_cmdline`、`tool_versions`（nginx/wrk2/redis-server/redis-benchmark/sysbench/make/cpupower）、`nginx_config`（`worker_processes` + 配置全文 sha256）、`system_state`（irqbalance/tuned/THP）。③ `ace-formal.sh` 前置检查打印三项干扰项当前值，异常时 `WARN` 但**不阻断采集**（停服务属改变测量条件，需团队确认）。④ §9.2 新增字段说明，复现说明附录 A.1 同步 |
| 2026-12-15 | 评审口径同步：① 版本引用改为 methodology v0.5 / interface v0.6；② `cpu_util_scope` 产出改为 `"system-wide"`（旧值 `"system"` 汇总时归一）；③ `wrk2` 版本记录改为 banner 版本行 + 二进制 `sha256:<前12位>`（不判 `--version` 退出码，取输出里第一条 `wrk` 开头的 banner）；④ `--adaptive` 明确只检查 socket 并聚合已有 `run-*` 每轮摘要（`run-01` / `run-rep-<N>`），不启动 Agent，端到端归 Issue #20 未关闭前不得按已验收；⑤ 删除 §11.1 自检声明（该脚本不随本手册交付），清理不存在的文档引用；⑥ `summarize.py` 每轮摘要扫描由 `run-rep-*` 放宽为 `run-*`（以含 `agent-summary.json` 或 `decisions.jsonl` 的目录为轮次目录，无关目录不计） |
| 2026-12-18 | #20 P0-1/P0-2：adaptive real 每 workload×rep 自动启停 Agent，落 `run-rep-<N>-<workload>/`，记录 `lifecycle.json`（存活/退出码/validate/摘要门禁），invalid 轮不入均值；基线 C 仅 6.6、目录段加 `-appendix`、fingerprint/summary 标 `appendix=true`；schema/旧布局兼容不变 |
| 2026-12-21 | 正式 mixed 采用 A2 分核布局：`run_all.sh` 新增 `--server-cpus`/`--client-cpus`（须成对、不相交、无共享 SMT 兄弟、落在 `--cpuset` 内），sysbench/预热/nginx 仍用 `--cpuset`；`run_mixed.py` 给 redis-benchmark 单独 `taskset`，并通过 Redis `INFO server` + `/proc/PID/task/*/status` 校验 redis-server 全线程亲和；`run_all.sh` 在跑任何 workload 前预检（real 含 Redis 亲和），不匹配退出 4；`env-fingerprint.json` / `summary.json` 新增 `mixed_placement`，`compare_results.py` 将其纳入跨目录漂移检查；省略两项参数时保持旧单 cpuset 行为 |
| 2026-12-18 | Issue #12/#20 口径与基线状态检查：latency 字段 `timeout_rate` → `error_rate = non2xx / requests`，新增 `socket_timeout_count`（解析 wrk2 `Socket errors`）；`run_all.sh` real 模式新增基线 A `sched_ext=disabled` 检查、基线 B 自动启动/校验/仅停止自己 PID 的 `--policy` 调度器；fingerprint 新增 `sched_ext_ops` / `target_policy`；mixed v1 与系统干扰项目标状态写入 methodology |
| 2026-12-20 | 指纹三处修正（不改指标键）：`scx_version` 支持 `SCX_BIN_DIR` 并新增 `scx_binary`（路径 + sha256）；`tool_versions.wrk2` 解析并哈希真实 ELF（跳过诊断 PATH 包装脚本），支持 `ACE_WRK2_BIN`；`nginx_config` 从运行中 nginx master 的 `-c` 读取实际私有配置（新增 `config_path`），避免误记系统默认配置 |
