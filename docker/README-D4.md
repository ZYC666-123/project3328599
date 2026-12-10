# D4 环境交付与 L1 容器联调

本目录的 D4 交付用于在 openEuler 24.03-LTS-SP3 用户态容器中运行 Agent L1。容器共享宿主机内核，不包含独立内核，也不代表已完成 D7 的真实 sched_ext 热切换。

## 1. 环境预检

在仓库根目录运行：

    bash docker/env-check.sh

脚本会生成 results/env-fingerprint.json，记录 Python、Docker、内核版本、sched_ext、BTF、cgroup v2、CPU 拓扑及可用 scx 工具。

- 默认模式：Python 3.11+、Docker CLI 和 Docker daemon 为阻塞项；宿主内核特性以 WARN 提示。
- 严格模式：额外要求宿主 6.12.x、sched_ext、BTF、cgroup v2 和至少 16 个逻辑 CPU。

    bash docker/env-check.sh --strict

严格模式用于检查目标 L1 主机是否具备内核联调条件。仅运行模拟 Agent 时，可先使用默认模式。

## 2. 构建镜像

必须从仓库根目录执行，构建上下文为整个仓库：

    docker build -f docker/Dockerfile -t ace-agent:dev .

Dockerfile 基于 openeuler/openeuler:24.03-lts-sp3，安装 Python/PyYAML、clang/LLVM、libbpf、bpftool、dwarves、make、git 和 iproute-tc。

镜像构建阶段会自动执行：
1. python3 -m agent.cli --help，验证 CLI 和依赖可导入；
2. 使用 config/profiles/l1.yaml 执行 2 个模拟窗口；
3. 检查 summary 中 windows=2、failed=0、degraded=false。

上述 smoke test 通过，Docker build 才会成功结束。

## 3. 容器内运行 Agent

以下命令支持 agentctl 和简写 profile l1：

    bash docker/run-dev.sh agentctl run \
      --profile l1 \
      --steps 30 \
      --interval 0.1 \
      --log results/d4/decisions.jsonl \
      --summary-json results/d4/agent-summary.json \
      --quiet

也可以省略 agentctl：

    bash docker/run-dev.sh run --profile l1 --steps 30 --interval 0.1

脚本会从自身位置定位仓库根目录，不依赖当前 shell 所在目录；默认镜像为 ace-agent:dev。镜像不存在时，可设置 BUILD_IF_MISSING=1 自动构建。

默认 PRIVILEGED=1，用于需要访问宿主 sched_ext/BPF 的 L1 调试。仅运行 MockBackend + simulated observer 时，可用 PRIVILEGED=0 降低容器权限：

    PRIVILEGED=0 bash docker/run-dev.sh run --profile l1 --steps 30 --interval 0.1

## 4. 验收结果

容器运行结束后，在仓库根目录检查：

    cat results/d4/agent-summary.json
    python3 -m agent.cli validate decisions results/d4/decisions.jsonl

D4 L1 功能验收建议满足：

- windows 等于请求的 --steps；
- failed=0；
- degraded=false；
- decisions JSONL 校验退出码为 0；
- results/env-fingerprint.json 与运行摘要一并留存。

## 5. 通过 Unix Socket 联调 D2 Mock

如果要让容器中的 Agent 调用独立的 policy_service，而不是 profile 默认的进程内 MockBackend：

    sudo mkdir -p /run/ace
    python3 kernel/policy_service/server.py \
      --transport unix \
      --socket /run/ace/policy.sock

另开终端运行：

    bash docker/run-dev.sh run \
      --profile l1 \
      --backend unix:///run/ace/policy.sock \
      --steps 30 --interval 0.1

run-dev.sh 会在宿主机存在 /run/ace 时将其挂载进容器。该步骤验证容器到 D2 Mock 的 Unix Socket 通信；它仍不等于 D7 真实 scx 加载。

## 6. 范围边界

- D4：openEuler 用户态镜像、环境指纹、容器启动及 Agent L1 闭环。
- D2：policy_service Mock 和 HTTP/Unix Socket 接口契约。
- D7：真实 scx_simple / scx_rusty 加载、热切换、watchdog 与回滚验证。

D4 的 Docker 构建 smoke test 和容器 L1 运行不能替代 D7 的真实内核验收。
