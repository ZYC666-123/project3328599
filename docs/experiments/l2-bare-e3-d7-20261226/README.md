# L2-bare 两轮诊断记录（截至 2026-12-26）

**Route B 五档时间片的 HTTP p99 配对中位数均高于 default，暂保留 default。D7 真实后端和两种 Agent 配置均通过功能冒烟。** 两轮均为 openEuler 6.12.119 裸机诊断，`formal=false`，未合并到原 45 份正式样本。

## 第一轮 · B4 和 Route B 时间片扫描

批次 `rc2-kzlt3apb`。B4 为 `f4d1a6c7a2fc3c14112e964a631f3d3dae0e1807`，结果 PASS/complete，内置 D7 检查通过。Route B 为 `fe0b305b5f3944b18d016e1f24dabaa50ac01d84`。A 为 default，B 为 scx_ace，固定 preempt_us=0、affinity=none。每档 6 对，AB、BA 交替。wrk2 使用 CPU 0–15、8 线程、64 连接，目标 2500 请求/秒，访问本机 18081 端口。每次预热 10 秒、测量 60 秒。

下表按每对的 (B/A − 1) × 100% 计算，再取档内中位数。延迟越低越好，负值计为 B 胜。

| 时间片 | p99 变化 | p99 胜数 | p50 变化 | p50 胜数 |
|---|---:|---:|---:|---:|
| 1 ms | +1.03% | 0/6 | −2.37% | 6/6 |
| 2 ms | +0.21% | 3/6 | −0.71% | 4/6 |
| 4 ms | +0.14% | 3/6 | −1.50% | 5/6 |
| 8 ms | +1.25% | 2/6 | −0.72% | 3/6 |
| 16 ms | +1.15% | 0/6 | −0.36% | 4/6 |

60 次测量的非 2xx 和超时计数均为 0。五档 p50 均有下降，主指标 p99 未显示稳定收益。每档仅 6 对，不能据此判断小幅差异具有统计显著性。详见 [60 次测量](samples.csv)、[30 对差值](pairs.csv) 和 [五档汇总](summary.csv)。

### E3 复核与原始异常

原包根目录 result.json 保留 `validate RuntimeError('ACE start count')`。扫描子目录 result.json 为 PASS。外层校验多计了一次 taskset 启动 nginx 的记录。修正后的 C 侧 joint.py 仅将启动命令首项文件名为 scx_ace 的事件计入 30 次加载。31 次停止均正常，运行前后快照一致。原始证据保持不变。

| 标识 | SHA256 |
|---|---|
| 原始证据 ZIP | `1ad5973476c8e85b7cd3ecb4898a704fed99868f8c752c9beeccd1b67ef4d411` |
| 实测 route_b.py，对应 plan.json 的 runner | `a052925e3b717d57ab84e4091d825e64ed85e7b885774b44e51ad0f39bb24b59` |
| 离线复核所用修正版 joint.py | `4dac53579eddc0c0c77def612f6b87280c8ce25b2e6b0a0361dc2e82e0d1f3a9` |
| [独立复核脚本 v1.0](verify_e3.py) | `d9d5afb411958e47f9a9e608a37f9208fbc518080ded16effba5de28ded4c030` |

旧版 `3e76f55` 绑定旧 B4，计数修复位于 C 侧校验逻辑。原始包未记录当时 joint.py 的摘要。持有团队原始 ZIP 的复核人可用 Python 3.11+ 在本目录执行以下命令。

~~~bash
python3 -IBS verify_e3.py /path/to/evidence.zip
~~~

复核校验 394 项摘要、冒烟与扫描内包、启动参数和计数，按已归档样本重算配对及汇总。未重新解析 wrk2 原始分位数。

## 第二轮 · D7 真实切换及 Agent 冒烟

团队提交 `294f052e4352b32aed56ac10599ede17885c7d2d`。预检 `d7-_bmt9tw3`，执行 `d7-67ehriao`。B1 加载 simple 用时 101 ms，切换 rusty 用时 264 ms，随后正常卸载。真实服务契约类 TestRealPolicyService 通过 8/8。对本批 simple 子进程定向发送 TERM 后 fallback 置位，卸载后保持，重新加载 rusty 用时 201 ms，fallback 清零。该场景为受控退出，未触发内核 watchdog。

| B3 配置 | 可用窗口 | 决策 / 实际切换 | failed / degraded | 校验退出码 | 实测动作 |
|---|---:|---:|---|---:|---|
| l3-d7 | 70/70 | 1 / 1 | 0 / false | 0 | default → scx_simple，101 ms |
| l2 | 70/70 | 2 / 1 | 0 / false | 0 | 预置 scx_simple → default，验效通过，另一次无需切换 |

两份临时配置共用私有 Unix socket 和真实后端，各自读取独立 Observer 数据。每轮 70 步、间隔 1 秒。启动时各跳过 2 条积压记录，质量为 warn，reportable=true。L2 的活跃 scope 记录匹配 73/73，Agent 缺窗 0。L2 原配置四类均指向 default，验证的是卸载回默认策略；日志中的 0 ms 是客户端固定返回值。未验证 L2 主动选用 SCX、负收益回滚或业务提速。

两批结束均为 disabled、ops 空、无实验进程残留，环境快照一致。详见 [D7 证据摘录](d7-results.json)，包含原 ZIP 摘要、调用响应、状态、决策和质量字段。主机路径及完整系统日志留在团队原始证据中。
