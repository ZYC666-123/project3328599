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
| D7 simple → rusty → unload | BLOCKED | 待回传 result.txt 与 API、sysfs 和日志证据 |
| A3 attach、cgroups、JSONL 校验 | BLOCKED | 待目标机采集并回传校验退出码 |
| 真服务异常恢复与 l2/l3-d7 冒烟 | BLOCKED | 待 C/B 运行并回传摘要、日志路径 |
| L2-stock 6.6 兼容冒烟 | BLOCKED | 待 C 或 A 在 6.6 环境回传降级证据 |
| L2-bare 正式性能矩阵 | BLOCKED | 待 C 完成有效轮次，回传 summary、IQR 与图表 |

每行补充测试提交 SHA、执行时间、运行人、失败原因或证据路径。只在相应实测判据满足后填写 PASS。
