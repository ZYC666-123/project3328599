# D4 · 在 openEuler 用户态复现 ACE

[项目首页](../README.md) · [开发指南](../docs/development.md) · [正式性能记录](../docs/experiments/formal-f6e5b53/README.md)

Docker 供 A 侧内核开发与 B 侧 Agent 联调。默认路径使用模拟观测和模拟后端。C 侧的正式对照运行在独立的 openEuler 24.03 LTS-SP3 x86_64 裸机上。容器共享宿主内核，拉取 SP3 用户态镜像不会安装 Linux 6.12.119。

## 1. 从干净检出开始

在仓库根目录用 Bash 执行。推荐 Linux x86_64，Docker 服务可以运行 Linux 容器。首次构建需要访问 Docker Hub 和 openEuler 软件源，耗时取决于网络。无需在宿主安装 Python 或启用特权。

```bash
docker info
bash docker/check-l1.sh
```

脚本从当前源码构建 ace-agent:dev，打印镜像 ID 与架构，然后在只读文件系统、无网络、非 root、无额外能力的容器中重复验证。镜像不挂载宿主仓库、服务套接字或 cgroup。构建和独立运行各执行一轮，每轮约 5 秒。以退出码 0 且最后输出 ACE L1 mock PASS 为通过依据。

[验证程序](smoke.py) 先检查 L1 配置，再列出工具、运行 30 窗和校验 decisions。通过要求为 mock、simulated、windows=30、applied≥1、failed=0、degraded=false、reportable=true、非空日志行数与 decisions 一致且 validate 返回 0。临时记录随进程清理。模拟应用不改变宿主策略。

## 2. 离线复验

在联网的同架构机器上先按第 1 节构建。记录源码提交、镜像 ID 和架构，传递相同提交的仓库和以下两个文件。

```bash
git rev-parse HEAD
docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' ace-agent:dev
docker save -o ace-l1.tar ace-agent:dev
sha256sum ace-l1.tar > ace-l1.tar.sha256
```

在隔离的评测机上确认同名标签不会覆盖需保留的本地镜像，校验成功后再加载。

```bash
sha256sum -c ace-l1.tar.sha256 && docker load -i ace-l1.tar
docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' ace-agent:dev
```

核对 ID、架构与源码版本一致后执行 `bash docker/check-l1.sh --offline`。该模式不构建、不拉取。镜像缺失或摘要不一致时停止。不要把镜像归档提交到 Git。只传源码不能完成首次离线构建。

## 3. 依赖与适用范围

| 用途 | 依赖及检查 |
| --- | --- |
| 基础镜像 | [openEuler SP3](https://hub.docker.com/r/openeuler/openeuler)，Dockerfile 固定镜像索引摘要。RPM 随源更新，离线复验以成品镜像 ID 为准 |
| L1 运行 | python3 ≥ 3.11、python3-pyyaml ≥ 6.0。默认构建只启用 SP3 的 OS 源。镜像内实测版本为 3.11.6 与 6.0.1，实际版本由 smoke.py 输出 |
| 测试 | 本检查使用标准库与 PyYAML。项目元数据另列 pytest，镜像直接从源码启动，不执行 pip install .，不需要 pytest 或 wrk2 |
| 可选编译 | gcc、make、git、clang、llvm、bpftool、dwarves、libbpf-devel、elfutils-libelf-devel、zlib-devel、pkgconf、iproute。使用 SP3 的 iproute 提供 tc |
| 真实切换 | 宿主提供 sched_ext、BTF、cgroup v2、Observer、策略服务和匹配的 SCX v1.0.10 二进制。镜像不分发这些宿主服务和调度器 |

可选工具镜像按以下命令单独构建。它检查工具、libbpf 元数据和 Clang 的 BPF 目标。开发时用 run-dev.sh 挂载工作树。完整 Observer 或 B4 构建还取决于宿主 BTF 和对应版本的头文件、静态库及工具链，不能由编译探针替代。

```bash
docker build --build-arg WITH_BPF=1 -f docker/Dockerfile -t ace-agent:bpf .
IMG=ace-agent:bpf bash docker/run-dev.sh tools list
```

## 4. 开发联调与保留日志

仅对可信工作树使用 run-dev.sh。该脚本将当前仓库挂载到 /ace，使用工作树代码，区别于第 1 节直接验证镜像快照。默认按当前用户运行，不使用特权、不绑核、断网、不连接宿主 ACE 服务。重用目录会混入旧日志，以下示例每次新建目录。

```bash
mkdir -p results
out=$(mktemp -d results/d4-XXXXXXXX)
bash docker/run-dev.sh run --profile l1 --steps 30 --interval 0.1 \
  --log "$out/decisions.jsonl" --summary-json "$out/summary.json" --quiet &&
bash docker/run-dev.sh validate decisions "$out/decisions.jsonl"
```

- IMG 设置镜像，BUILD_IF_MISSING=1 允许缺少镜像时构建。更新依赖后需重新构建。
- CPUSET 默认 none。只有核对宿主与容器实际允许集合后才设置，例如 CPUSET=0-3。配置中的 cpuset 字段本身不执行绑核。
- 支持 l1、l2、l2-degraded、l3 和 l3-d7 简写。真实配置需要宿主服务和相应权限，不能仅切换名称就复现实机。
- HOST_ACE=1 显式接入本机 /run/ace/policy.sock 和 /var/lib/ace。即使只读挂载，套接字仍可执行改变宿主策略的请求。PRIVILEGED=1 单独开启特权内核调试。两者仅限专用联调主机，普通验证均不需要。

## 5. 排查与恢复

可选的 `bash docker/env-check.sh` 需要宿主 Python 3.11+，向 results/env-fingerprint.json 写入环境信息。加 --strict 后还检查 6.12.x、sched_ext、BTF、cgroup v2 与当前进程是否可使用参考 CPU 0–15。它面向本地 Linux 主机，不证明 Docker 虚拟机、工作负载 scope 或远程 daemon 具备相同权限。

| 首个失败点 | 处理方式 |
| --- | --- |
| 镜像下载或 dnf 失败 | 核对 Linux 架构、镜像仓库与 SP3 源连通性，必要时使用已校验的同版本离线镜像 |
| 找不到镜像内文件 | 在根目录构建并核对 .dockerignore、镜像 ID 和版本。不要用挂载本地源码掩盖镜像缺失 |
| 写入失败或 decisions 不一致 | 检查临时目录、新建日志目录和用户权限，保留首错与 summary，不通过提权规避 |
| 模拟失败 | 停止后续步骤。回传提交、镜像 ID、构建或运行输出、退出码与可用的脱敏日志 |

第 1 节容器自动删除，无需卸载宿主调度器。真实联调失败时停止后续负载，按原验收流程恢复自有策略与服务，核对 state、ops、进程和资源配置，保留现场日志。不要卸载其他进程持有的策略。
