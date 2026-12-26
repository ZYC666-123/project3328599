# L2-bare 验收与 E3 复核

本轮仅做功能验收和 HTTP 对照，全部为 `formal=false`。保留原 45 份正式样本。下列批次独立执行，不合并统计。

## 版本与证据

| 批次 | 实测版本 | 范围 |
|---|---|---|
| cg-OlovA2Vb | 294f052e4352b32aed56ac10599ede17885c7d2d | cgroup v2 权限、写入与恢复 |
| d7-67ehriao | 294f052e4352b32aed56ac10599ede17885c7d2d | B1 真实后端、B3 Agent 冒烟 |
| rc2-kzlt3apb | f4d1a6c7a2fc3c14112e964a631f3d3dae0e1807 | B4 编译、切换、回滚与卸载 |
| rc2-kzlt3apb | fe0b305b5f3944b18d016e1f24dabaa50ac01d84 | Route B 预检及 60 次 HTTP 测量 |

## 资源控制与策略服务

cgroup 清单 28 项摘要一致。工作负载 scope 的有效 CPU 为 0–15。临时启用资源控制后，cpu.weight 从 100 改为 200，cpu.max 从 max 100000 改为 20000 100000，读回与目标一致。未授权的 system.slice 请求被拒绝。恢复后读回与初始一致，关闭控制后返回 applied=false、reason=disabled。授权检查与实际写入均需验证。

B1 真实后端契约测试通过 8/8。加载 Simple 用时 101 ms，切换 Rusty 用时 264 ms。受控异常退出使 fallback 置位，卸载后保留，重新加载 Rusty 成功后清除。前后快照一致，remaining 为空。

| B3 模式 | 有效窗口 | 实际动作 | 应用 / 失败 / 回滚 | 降级 |
|---|---:|---|---|---|
| l3-d7 | 70/70 | default → scx_simple，101 ms | 1 / 0 / 0 | 否 |
| l2 | 70/70 | 预加载 scx_simple → default，后续同目标跳过一次 | 1 / 0 / 0 | 否 |

两组 decisions 校验均为零错误。两组各有一次数据质量告警，分别跳过 2 条积压记录，均为 reportable=true。L2 另有 73/73 条 scope 活跃观测，缺失窗口为 0。该版本 L2 四类均映射 default，此测试验证回退和避免重复切换，不能据此推断自动选出了最优策略。

## B4 与 Route B

373444b 在 ace_dispatch 的地址计算处被 verifier 拒绝。修复后先拒绝负数及超出 1023 的 CPU 编号并返回队列 0，再约束实际寻址索引。Clang 17.0.6 在 enqueue、dispatch、tick 三处保留了掩码，最大字节偏移 4092。目标机 Linux 6.12.119 的 D7 通过，B4 返回 PASS/complete。

保持共享 FIFO、preempt_us=0、affinity=none。客户端和私有 nginx 均绑 0–15。wrk2 使用 8 线程、64 连接、2500 RPS，每臂预热 10 秒、计量 60 秒。A 为默认调度，B 为 scx_ace。每档 AB、BA 交替三次，按每对 (B/A − 1) × 100% 取中位数，负数表示延迟降低。

| 时间片 | p99 中位差 | p99 胜出 | p50 中位差 | p50 胜出 |
|---|---:|---:|---:|---:|
| 1 ms | +1.03% | 0/6 | −2.37% | 6/6 |
| 2 ms | +0.21% | 3/6 | −0.71% | 4/6 |
| 4 ms | +0.14% | 3/6 | −1.50% | 5/6 |
| 8 ms | +1.25% | 2/6 | −0.72% | 3/6 |
| 16 ms | +1.15% | 0/6 | −0.36% | 4/6 |

30 对中 p50 有 22 对下降，p99 仅 8 对下降。保留 4 ms 默认值，不宣称尾延迟提升或统计等效。结果限于本机和本次固定 HTTP 配置。

## E3 复核与复现

原始外层 result.json 保留 validate RuntimeError('ACE start count')。扫描日志包含 31 条启动记录，其中 1 条为 taskset 启动 nginx，30 条为 scx_ace。按启动命令首项的文件名过滤后，30 次加载与内核 30 次用户态注销一致。E3 离线复验通过 394 项摘要、60 次测量、30 对和五档汇总。E3 从样本表复算，另行从原始 wrk2 输出核对 p50 和 p99。无需重新采样。

旧版 3e76f55 与实测 fe0b305 的 route_b.py 仅 BASE 发生变化。计数修正在 C 侧外层 joint.py。下列 joint.py 摘要为 C 侧报告的修正版，原运行版本摘要未知，不回填。原始数据与补充证据分开保存。

| 对象 | SHA-256 |
|---|---|
| 实测 route_b.py | a052925e3b717d57ab84e4091d825e64ed85e7b885774b44e51ad0f39bb24b59 |
| C 侧修正版 joint.py（据补包说明） | 4dac53579eddc0c0c77def612f6b87280c8ce25b2e6b0a0361dc2e82e0d1f3a9 |
| verify_e3.py v1.0 | d9d5afb411958e47f9a9e608a37f9208fbc518080ded16effba5de28ded4c030 |
| 原始 rc2 ZIP | 1ad5973476c8e85b7cd3ecb4898a704fed99868f8c752c9beeccd1b67ef4d411 |
| E3 补包 | b62064249c9ddddc2dcf6424aa4b90f98d9f55dca724c2b13a0df1bb4ad89665 |
| cgroup ZIP | a028e83b7f1b93b10ab7a3aa1506e7aed862694d9bb56f884d54055624abcd05 |
| B1/B3 ZIP | 5b15c22a50dceb6b8ac142a560be5939ff2efccf5cbd64262256f6a86212b720 |

仓库根目录可运行离线单测和计划检查。E3 复验另需解压补包，在其目录运行最后一条命令，替换原始 ZIP 的实际位置。

~~~bash
python3 -IBS kernel/scx_ace/test_route_b.py
python3 -IBS kernel/scx_ace/route_b.py --plan
python3 -IBS verify_e3.py "evidence（b4-route-c2）.zip"
~~~

复验仅用 Python 3.11+ 标准库，预计数秒。预期 4 项测试通过、计划 60 臂、复验输出 Smoke and scan PASS。失败保留首错、输入摘要和原始包。复验不加载调度器。实际扫描限定已通过验收的 f4d1a6c 离线 B4 目录，依赖该目录的构建产物和恢复快照。当前仓库 HEAD 不能直接替代实测包。
