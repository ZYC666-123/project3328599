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

Copy the two binaries to the agreed runtime \`ACE_SCX_BIN_DIR\` only after the build and hash review. Keep the manifest and hashes with the L2-bare environment fingerprint in Issue #17/#19.

## Validation boundary

This script checks the kernel release and BTF, pins the upstream source tag, builds both binaries, and verifies their help output. It does **not** load sched_ext or prove a successful hot switch. Real validation remains on the target host:

\`\`\`bash
uname -r
cat /sys/kernel/sched_ext/state
sha256sum "$ACE_SCX_BIN_DIR"/scx_simple "$ACE_SCX_BIN_DIR"/scx_rusty
sudo ACE_ENABLE_REAL_SCX=1 ACE_EXPECTED_KERNEL=6.12.119 \\
  ACE_SCX_BIN_DIR="$ACE_SCX_BIN_DIR" bash kernel/policy_service/verify-d7-real.sh
\`\`\`

Do not mark D7/A3 or performance tests PASS from build success alone. Preserve the real sysfs, service and kernel log evidence separately.
