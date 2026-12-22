# 原生6.6基线C兼容性附录

2026-12-22在L2-bare数据机采集，团队代码固定2bf002f61eb3900bb027ddbb1b765fca1e4bb917。内核6.6.0-132.0.0.111.oe2403sp3.x86_64。HTTP、编译、mixed各五次，共15个真实样本。三个summary与fingerprint均标记appendix=true，reps_found=5。采集退出0、errors=[]。本批只跑默认调度，未运行Agent，不证明最新Agent降级能力。

|指标|中位数|IQR|样本数|
|---|---:|---:|---:|
|HTTP p99微秒|1779.8|8.6|5|
|编译秒|9.421|0.013|5|
|mixed GET请求/秒|109493.04|2169.2|5|
|mixed Redis p50微秒|231|0|5|

以上仅作6.6兼容性附录，与6.12主数据独立归档，不作跨内核性能提升结论。旧C数据保留。本次采用当前harness的分核布局，Redis服务端0-7、客户端8-15、sysbench/nginx0-15。

## 证据

baseline-C-02ytd8tg.zip保留完整results、原始测量、指纹、summary、运行命令、服务配置、恢复快照及内部逐文件摘要。CRC和内部摘要核验通过。前后环境快照一致，私有服务退出。terminal.log记录BASELINE_C_APPENDIX_PASS samples=15和BASELINE_C_RC=0，recovery-readback.txt记录6.6、sched_ext不可用及恢复状态。原Observer显示active不能代替其在6.6上的数据有效性验证，本轮不依赖它。

原包SHA256为c6bf103753dfd7bcb3e7b075ea80af842991b7dd0a058a0b0e272c97e79d1ff0。SHA256SUMS用于校验本目录文件，清单本身不列入自身摘要。

原数据为兼容性附录，主compare_results会排除baseline C。不能将其排除理解为采集失败。完整原始测量与配置以ZIP为准。
