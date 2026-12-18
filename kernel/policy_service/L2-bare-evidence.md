# L2-bare 证据与回执

在 C 的 openEuler 24.03-SP3 裸机启动 6.12.119，预留独占测试时段，按本机拓扑确认 P 核 CPU 列表。用 [SCX 构建说明](../scx/README.md) 生成 v1.0.10 二进制与 manifest。确认证据父目录已存在。

```bash
bash kernel/scx/build-scx-v1.0.10.sh
D7_EVIDENCE="/var/tmp/ace-d7-$(date -u +%Y%m%dT%H%M%SZ)"
sudo env ACE_ENABLE_REAL_SCX=1 SCX_BIN_DIR="$HOME/ace-scx-artifacts/v1.0.10/bin" \
  bash kernel/policy_service/collect-d7-evidence.sh "$P_CPUSET" "$D7_EVIDENCE"
sudo cat "$D7_EVIDENCE/result.txt"
```

采集器用独立 Unix socket 启停自己的服务，并将服务和验证器绑定在指定 CPU 上。回传 `result.txt`、`host.txt`、构建 manifest、各阶段 API 响应和 `acceptance.log` 的关键行。完整 `collector.log`、`service.log`、`dmesg-tail.txt` 和原始日志保留在数据机。换用新的证据目录复跑。

A3 按 [observer 文档](../observer/README.md) 构建并启动，记录实际亲和性、采集起止时间与新增行数，至少采集 60 秒。执行 `python3 -m agent.cli validate observations /var/lib/ace/observations.jsonl`，记录退出码和 cgroups 可用性。随后按 [评测运行说明](../../eval/README-运行说明.md) 在常规 socket 上启动服务并完成 l2/l3-d7 Agent 冒烟及 A/B/adaptive 数据采集。先由 C 核对评测 runner 的策略状态、绑核、摘要与有效轮次，再进入正式矩阵。

| 验收项 | 状态 | 命令 / 关键输出 / 证据路径 |
| --- | --- | --- |
| L2-bare 指纹与 scx 构建 | BLOCKED | 待目标机执行并回传 manifest 与 SHA256 |
| D7 simple → rusty → unload | PASS（C 的 run5 汇总） | 2026-12-15 23:38:56 +08:00，8427ed4，C 在临时副本绕过嵌套 taskset 采集报错后运行 collect-d7-evidence.sh，100/265 ms，最终 disabled，exit 0，5/5 PASS。/var/tmp/ace-d7-20261215T153856Z。修复后的脚本待复测。 |
| A3 attach、cgroups、JSONL 校验 | BLOCKED | 待目标机采集并回传校验退出码 |
| 真服务异常恢复与 l2/l3-d7 冒烟 | BLOCKED | 待 C/B 运行并回传摘要、日志路径 |
| L2-stock 6.6 兼容冒烟 | BLOCKED | 待 C 或 A 在 6.6 环境回传降级证据 |
| L2-bare 正式性能矩阵 | BLOCKED | 待 C 完成有效轮次，回传 summary、IQR 与图表 |

每行补充测试提交 SHA、执行时间、运行人、失败原因或证据路径。只在相应实测判据满足后填写 PASS。

## #17 自研调度器的构建与验收

A 与 C 在 L2-bare 上确认独占窗口，使用包含本工具的同一仓库提交。以普通账号执行构建。下例复用 SCX v1.0.10 构建助手的默认目录，如果 simple/rusty 已安装，请将 SCX_BIN_DIR 指向经过校验的安装目录。

```bash
set -euo pipefail
: "${P_CPUSET:?请先按本机 P 核拓扑设置 P_CPUSET}"
export SCX_BIN_DIR="${SCX_BIN_DIR:-$HOME/ace-scx-artifacts/v1.0.10/bin}"
SCX_SRC="${SCX_WORK_DIR:-$HOME/src/scx-v1.0.10}"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
PACKAGE="$HOME/ace-scx-artifacts/ace-$STAMP"
EVIDENCE="/var/tmp/ace-17-$STAMP"
bash kernel/scx_ace/package.sh "$SCX_SRC" "$PACKAGE"
sudo env ACE_ENABLE_REAL_SCX=1 python3 kernel/scx_ace/acceptance.py \\
  --cpuset "$P_CPUSET" --scx-bin "$SCX_BIN_DIR" --package "$PACKAGE" --output "$EVIDENCE"
sudo cat "$EVIDENCE/result.json"
```

前置条件为 Python ≥3.9 且具备 pidfd 支持、curl、taskset、systemd、6.12.119 和 BTF；simple/rusty 的构建步骤在上文。使用全新的 package 和证据目录。包内含可执行文件、SHA256SUMS 和 manifest.txt。保存包在仓库外。

验收先运行 #23，再启动独立服务。记录完整热切换、非法输入、非默认参数幂等、启动失败回滚与 watchdog 恢复。故障注入使用私有目录替换 rusty 链接，再通过 pidfd 终止本服务持有的 ace 子进程。核对 events.jsonl、service.log、scheduler-logs/ 和 d7/。参数检查覆盖真实进程 argv；性能影响由 workload 对照测量。

| Issue #17 回执 | 执行记录 |
| --- | --- |
| 主机、项目提交、scx 源提交、二进制 SHA256 | 待目标机生成 manifest.txt 和 SHA256SUMS |
| #23、#17 切换及最终 disabled | 待执行，记录 d7/result.txt 与 result.json |
| 非默认参数、失败回滚、watchdog | 待执行，引用 events.jsonl 和 service.log 时间段 |
| 性能对照 | 待 C 单独采集，记录有效轮次及 summary 路径 |

每次把实际命令、关键输出和日志路径回填 #17，原始日志和二进制留在数据机。失败保留本轮证据并在新目录重跑。
