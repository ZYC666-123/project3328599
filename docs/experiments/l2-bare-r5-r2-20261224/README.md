# L2-bare 两轮验收记录（2026-12-23 至 24 日）

Observer 五窗和网络探针通过。R5 首轮卸载 LAVD 后发现僵尸子进程，R2-C1 复验通过同一常驻服务连续六轮回收检查。**六轮均使用 SIGKILL，尚未验证仅靠 SIGTERM 即可完成退出。**

环境为 openEuler、内核 6.12.119、cgroup v2、SCX v1.0.10。R5 基于团队提交 8fb8589，R2 修复包声明版本 0d27ed4。两轮均为 formal=false，未改动 45 个正式样本，不用于推断业务性能收益。

## 第一轮 · R5 分项验收

| 项目 | 观测结果 | 结论 |
|---|---|---|
| LAVD 回收 | 第 1 轮卸载报错。内核已 disabled、ops 为空，但服务 PID 2190 下仍有子进程 2212 处于 Z 状态 | 未通过，停止该项 |
| Observer v0.8 | 另行采集 5 窗，ace-workload.scope 出现并匹配 5/5，errors=0，validate_rc=0，恢复读回通过 | 通过 |
| ace-net | 另行在隔离网络命名空间自测，latency / bulk 的 DSCP 分别为 52 / 4，探针卸载干净，退出码 0 | 通过 |

## 第二轮 · R2-C1 仅复验 LAVD 回收

常驻策略服务 PID 2076。每轮加载 LAVD 后执行 sleep 3，再请求卸载。六轮卸载后均为 disabled、ops 为空、无子进程、fallback=false。结束时环境快照一致，执行退出码 0。

| 轮次 | LAVD PID | 回收耗时（ms） | 子进程退出码 |
|---:|---:|---:|---:|
| 1 | 2093 | 1265 | -9 |
| 2 | 2119 | 1265 | -9 |
| 3 | 2142 | 1215 | -9 |
| 4 | 2165 | 1215 | -9 |
| 5 | 2188 | 1214 | -9 |
| 6 | 2212 | 1216 | -9 |

回收耗时中位数为 1215.5 ms。服务日志显示每轮都在停止请求后约 1 秒发送 SIGKILL。修复包将 2 秒总预算的剩余时间分出一半用于等待正常退出。建议测量内核注销与进程退出之间的间隔，再评估等待时间分配。

## 原始证据索引

下表为 C 侧留存的证据包，未上传原始日志。第一轮核对 reap-out/after-1.json、ace-net.log、scope-summary.json 和 readback-summary.json。第二轮核对 output/service.log、output/reap/after-*.json、rounds.json 和 termination.json。

| 项目 | 批次 | SHA256 |
|---|---|---|
| reap | diag-20261223-230659-sz_tk9tj | 4ed6fbd903747182d278ca0e68ebb95233c01303b3d679f93010e70f8c9b094a |
| net | diag-20261224-101608-cwk8k7gc | 4bff5bfd800ea42c954d724f29dd556b6e746569890c36dd007ded9586398dfe |
| scope | diag-20261224-101634-6j3hjg9l | f95fb90a476ca85d9f175babbf915ff9b5046143b62d827f42c04977c72f100b |
| readback | diag-20261224-102237-ljtebt7b | ec836fa0482bc0862d47804fe9b112c4d1e2abc6504058aebcd8c4751e8c9eaa |
| reap-r2 | r2-cxg4gkim/go-ac08sc9_ | 791d50686d7871bed9c1c0b7f9bb4c95eb591437d80a510a84e10df7f17f3749 |
