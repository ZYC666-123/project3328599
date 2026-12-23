# ACE 网络流量感知 hook

独立实验，不修改 Agent 或 CPU 策略。只在临时网络命名空间的专用 veth 上验证。没有转发、限速或网络性能收益声明。IPv4 DSCP = tos >> 2。EF 46 和 12 个 AF 码点记为 latency，BE/CS0 记为 bulk 并按位或入 0x40000000，保留原 mark 的其余位。未识别的码点直接放行。只解析普通 Ethernet IPv4，不解析 VLAN 和 IPv6。标记可能与策略路由或防火墙冲突，勿接入业务网卡。

## 交接给 C

要求 Linux、root、支持 netns、veth、clsact、cls_bpf 和 BPF syscall，自测还需 cls_fw 与 gact。具备 clang 的 BPF 后端、gcc、Linux UAPI、libbpf 开发头、支持 BTF map 的 iproute2、bpftool、util-linux、bash 和 Python 3。脚本从专用目录构建，不改 systemd、cgroup、LSM 或调度器。

在项目根目录记录版本。先执行以下离线检查。

    git rev-parse HEAD
    bash kernel/ace_net/ace-net.sh build
    python3 -m unittest discover -s kernel/ace_net -v

在独立实验环境执行以下命令。保留日志、退出码、内核版本和工具版本。脚本创建一次性网络命名空间和 veth。测试地址只在该空间内使用。

    sudo bash kernel/ace_net/ace-net.sh selftest > ace-net.log 2>&1
    echo $?
    cat ace-net.log

挂载后先查看零计数，再发送 64 种 DSCP × 4 种 ECN 的 UDP 数据报。预期 latency 52、bulk 4、其余 200 个不计入，发送端 tc -s 可核对挂载信息。接收端独立的 fw 过滤器通过 tc -s 检查带目标 mark 的 IPv4 包从 0 增至 4。脚本检查卸载后无 clsact，退出时释放 veth 与命名空间。预期退出码 0 和 PASS DSCP 52/4 and clean detach。计数不能证明路由或时延改善。失败请保留完整日志，勿在宿主网卡重试。

单步调试仅限同一临时命名空间内独占的 ace-tx 测试设备。依次运行 bash ace-net.sh attach ace-tx、bash ace-net.sh --show ace-tx、bash ace-net.sh detach ace-tx。已有 clsact 时拒绝挂载。程序通过本接口的 tc filter ID 读取 map，避免按全局同名 map 取错计数。
