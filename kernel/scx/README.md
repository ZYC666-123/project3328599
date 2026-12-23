# ACE SCX toolchain (pinned v1.0.10)

This helper builds the two upstream schedulers required by the A/B evaluation path:
- \`scx_simple\`: adaptive D7 expert and baseline smoke.
- \`scx_rusty\`: fixed-policy baseline B and D7 hot-switch target.

## Important environment rule

Build on the **L2-bare openEuler 24.03-SP3 + Linux 6.12.119 host**. Do not build from or copy preinstalled binaries out of the OVA. The OVA is only an isolated rehearsal environment; it is not the source of the L2-bare binaries.

The script pins upstream \`sched-ext/scx\` tag \`v1.0.10\`, records the source commit, kernel release and SHA256 of both outputs, and places binaries outside the repository.

## Dependencies

The upstream v1.0.10 build requires Meson >= 1.2, Clang >= 16 (>=17 recommended), Rust/Cargo >= 1.72, pkg-config, and the standard BPF/libbpf build dependencies (including libelf, zlib, bpftool and kernel BTF headers). Install packages from the enabled openEuler repositories; package names may differ by repository snapshot.

## Build

\`\`\`bash
bash kernel/scx/build-scx-v1.0.10.sh
\`\`\`

Optional output locations:

\`\`\`bash
SCX_WORK_DIR="$HOME/src/scx-v1.0.10" \\
SCX_OUT_DIR="$HOME/ace-scx-artifacts/v1.0.10" \\
bash kernel/scx/build-scx-v1.0.10.sh
\`\`\`

Expected outputs (not committed):

\`\`\`text
$HOME/ace-scx-artifacts/v1.0.10/
├── bin/
│   ├── scx_simple
│   ├── scx_rusty
│   └── SHA256SUMS
└── manifest.txt
\`\`\`

Copy the two binaries to the agreed runtime \`SCX_BIN_DIR\` only after the build and hash review. Keep the manifest and hashes with the L2-bare environment fingerprint in Issue #17/#19.

## Validation boundary

### LAVD 候选对照构建

在已有 SCX v1.0.10 源码和依赖的 L2-bare 主机上执行。离线时沿用下文的
`SCX_OFFLINE`、libbpf、bpftool 和 Cargo 缓存配置。

```bash
bash kernel/scx/build-scx-v1.0.10.sh --lavd-only
lavd_dir="$HOME/ace-scx-artifacts/v1.0.10-lavd"
(cd "$lavd_dir/bin" && sha256sum -c SHA256SUMS.lavd)
tar -C "$lavd_dir" -czf scx-lavd-v1.0.10.tar.gz \
  bin/scx_lavd bin/SHA256SUMS.lavd manifest-lavd.txt
```

用 `SCX_OUT_DIR` 覆盖输出目录时，相应调整 `lavd_dir`。归档包含二进制、
哈希及 SCX 源码提交。哈希校验通过后将 LAVD 加入候选服务使用的二进制目录，
确认 `GET /policies` 可见，再在空闲测试窗口执行：

```bash
python3 kernel/scx_ace/fixed_trial.py --trial scx_lavd --output lavd-smoke -- sleep 3
```

核对内核实际注册、正常卸载与恢复读回。通过后按成对交替方案跑 HTTP
default vs LAVD，标记为 `formal=false`。

This script checks the kernel release and BTF, pins the upstream source tag, builds both binaries, and verifies their help output. It does **not** load sched_ext or prove a successful hot switch. Real validation remains on the target host:

\`\`\`bash
uname -r
cat /sys/kernel/sched_ext/state
sha256sum "$SCX_BIN_DIR"/scx_simple "$SCX_BIN_DIR"/scx_rusty
sudo ACE_ENABLE_REAL_SCX=1 ACE_EXPECTED_KERNEL=6.12.119 \\
  SCX_BIN_DIR="$SCX_BIN_DIR" bash kernel/policy_service/verify-d7-real.sh
\`\`\`

Do not mark D7/A3 or performance tests PASS from build success alone. Preserve the real sysfs, service and kernel log evidence separately.

## L2-bare 离线构建

从已核验的本地源码和依赖构建。需要带 v1.0.10 tag 的 Git checkout、Meson ≥1.2、Ninja、Clang ≥16、jq、libelf、zlib、zstd 开发包、libbpf ≥1.4 静态库及其配套头文件、bpftool ≥7.5。C 的 run5 使用 Clang 17.0.6 和 bpftool 7.6.0。以下路径按现场替换，头文件目录应包含 bpf/libbpf.h。

```bash
export SCX_OFFLINE=1
export SCX_LIBBPF_A=/path/to/libbpf.a
export SCX_LIBBPF_H=/path/to/include
export SCX_BPFTOOL=/path/to/bpftool
export SCX_WORK_DIR=/path/to/scx-v1.0.10
bash kernel/scx_ace/package.sh "$SCX_WORK_DIR" "$HOME/ace-$(date +%s)"
```

只打包 ace 时复用已安装的 simple/rusty。重建 simple/rusty 时另需 Rust/Cargo 和完整的 Cargo 缓存或 vendor 配置。先在源码目录按 cargo vendor 输出设置 .cargo/config.toml，再从项目根目录运行 bash kernel/scx/build-scx-v1.0.10.sh。脚本在 build-offline 构建并强制 Cargo 离线。检查包内 SHA256SUMS 和 manifest.txt，二进制留在机器上。
