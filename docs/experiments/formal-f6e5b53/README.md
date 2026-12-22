# L2-bare 首次正式实验，f6e5b53

本批 A 默认、B 固定 Rusty、adaptive，各运行 HTTP、编译、mixed 三种业务，每种五次，共45样本。汇总 COMPLETE，9组合纳入，0排除。按本轮所记录配置，未观察到adaptive相对A的主要指标改善。结果包含已知质量告警，COMPLETE表示矩阵完整，不表示性能有收益。

## 文件

- raw/formal-ri6a4_yq.zip 包含原始243文件，含45份raw指标、summary、fingerprint、15份Agent生命周期与决策、观测和策略服务日志、CPU与服务状态、二进制摘要、原始命令和242项文件哈希。
- raw/terminal.log 保留运行末行、MATRIX_RC与导出路径。
- raw/recovery-readback.txt 保留现场恢复读回。
- comparison.md 为中位数/IQR汇总与告警，comparison.csv和comparison.json为结构化版本。
- samples.csv 将45份raw指标按样本展开，便于Excel分析。属于派生表，原始证据以ZIP为准。
- SHA256SUMS 校验上述文件。本文件未列入自身清单。

## 环境与结果边界

代码固定 f6e5b532579d16d8cacefc246a74523d77c6804c，Linux 6.12.119，同机同boot，SCX v1.0.10。三组cpuset 0-15，Redis服务端0-7、客户端8-15，sysbench使用0-15。完整配置、固定变量实际应用、服务及THP状态、私有nginx配置均在原包。

adaptive实际为规则路由，HTTP和mixed五轮均决策为idle并应用Simple，编译五轮均决策为latency并应用Rusty。学习、劣化验证及显式cgroup动作关闭。不能把本批结果概括为所有后续Agent版本的效果。

|主要指标，中位数|A|B|adaptive|adaptive相对A|
|---|---:|---:|---:|---:|
|HTTP p99微秒|1779.4|1809.8|1807.8|+1.60%|
|编译秒|9.029|9.044|9.042|+0.14%|
|mixed GET请求/秒|109397.23|105042.02|104832.80|-4.17%|
|mixed Redis p50微秒|239|247|247|+3.35%|

编译差异约13毫秒，不能据此认定稳定退化。HTTP p99不应写作p90。HTTP错误率与socket超时均0。正式各组退出码0、errors为空。

已知限制包括A→B→adaptive分块顺序、每格仅5次、历史观测跳过告警，以及一轮编译时间戳覆盖0.947与2001毫秒间隔告警。完整reasons见comparison.md。IQR比较不是显著性检验。mixed Redis先结束，约18–19秒，整轮sysbench约60秒，不能将全段上下文切换当作Redis专属指标。

## 复核与复现

在本目录执行 sha256sum -c SHA256SUMS 校验传输。原包解压到独立目录，保留内部结构。使用上述固定提交和相应离线依赖，可对解压的results运行

~~~bash
python3 eval/compare_results.py /path/to/unpacked/results --expected-reps 5 --profile l2-bare
~~~

本仓库目录用于保存既有实验结果。复算不会运行负载。后续诊断和新版本数据应独立归档，不覆盖本批原始包。
