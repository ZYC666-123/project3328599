# A 侧业务指标联调

沿用 ace.workload.v1 独立 JSONL。未改 Agent、policy_map 或原 Observation。以下命令在仓库根目录执行，使用 Python 3.10+。

## B 侧取值

| 业务 | 来源与粒度 | 字段 | 正收益 |
| --- | --- | --- | --- |
| Redis GET、SET 分开 | verified_completions / window | throughput_req_s | 候选值 / 基线值 − 1 |
| 同一操作的延迟 | verified_completions / window | latency_p99_us、latency_p50_us | 1 − 候选值 / 基线值 |
| 固定工作量编译 | make / run | builds_per_s | 基线耗时 / 候选耗时 − 1 |

使用 workload_metrics.gain(reference, candidate, field)，返回小数，0.05 表示改善 5%。需要 decision_eligible=true 且 estimated=false。缺标记、旧版 requests、redis_progress、redis_summary、wrk2_summary 均不能触发业务回滚。缺数据或比较失败时跳过，禁止填零。

调用方还需核对运行成功、策略生效、同机同负载、同测量阶段，剔除预热、跨切换、过期和重复窗口。series_id 由采集方固定，包含工具版本、并发、绑核、后台负载与环境标识，不能包含对照策略名。run_id 每轮唯一。以 run_id、operation、ts 和实际 window_ms 与同批 Observer 对齐。首窗可能不完整，毫秒取整重叠 1 ms 时按 bounds 同步裁剪。通过校验只代表数据可用，策略收益仍需重复对照。

## C 侧逐请求采集

每种操作一条独立流。按以下顺序逐行写入。此例只有一个请求，故不可决策。

```jsonl
{"type":"start","operation":"GET","start_ns":1000000000,"run_id":"r1","series_id":"client1-host1-load1"}
{"type":"request","seq":1,"completed_ns":1500000000,"latency_us":82,"ok":true}
{"type":"close","ts":2000,"completed":1,"dropped":0}
```

使用同机 Unix 时间，延迟用单调时钟。每次完成记录一条，失败也计入连续序号。只在确认该窗口所有完成记录已送达后写 close，ts 为 Observer 结束毫秒，completed 为从开始累计的完成数，dropped 为丢样数。采集端必须提供真实全量数据，转换器无法识别源头未上报且重新编号的漏样。每个窗口都要封口，包括空窗。截断、乱序、累计数不符或丢样会报错，文件模式只在命令成功后消费结果。

按左开右闭窗口计算成功数 × 1000 / window_ms，分位数按成功请求最近秩计算。起始残窗、有失败或成功数不足 100 的窗口保留 reasons 并禁用决策。100 是联调下限，无法保证 p99 稳定。

```bash
python3 kernel/observer/workload_metrics.py verified requests.jsonl --observations observations.jsonl > metrics.jsonl
```

### 无逐请求输出时的独立冒烟测试

只对本机专用测试 Redis 执行。先启动 Observer 和测试实例。探针会创建一个随机带过期时间的键，单连接串行 GET 或 SET EX，使用一字节值。两个操作分开跑，每次使用新目录。探针最多缓存 200 万条计时，结束后写出原始请求、所选窗口和指标。超时、回复错误或超限时整轮丢弃。它只支持同配置探针对照，不替代正式 redis-benchmark，也不提供在线回滚。正式并发压测需由客户端按上方协议导出。

```bash
python3 kernel/observer/redis_probe.py GET --port 6389 --series-id bare1-test1 --observations /var/lib/ace/observations.jsonl --output trial-get > get.jsonl
python3 kernel/observer/redis_probe.py SET --port 6389 --series-id bare1-test1 --observations /var/lib/ace/observations.jsonl --output trial-set > set.jsonl
```

## 编译整轮验效

读取 eval/workloads/_emit.py 成功生成的 real、measured=true 的 throughput 结果。build_id 应绑定源码、目标、工具链、缓存条件与机器。还会核对 jobs、profile、cpuset 和核数。仅使用 metrics.duration_s，保留为 build_duration_s，取倒数得到等效构建次数每秒。顶层 duration_s 是配置值，elapsed_wall_s 包含额外耗时。整轮策略必须固定，禁止将整轮结果复制给每秒窗口。

```bash
python3 kernel/observer/workload_metrics.py build throughput.json --build-id host1-source1-toolchain1-clean
```
