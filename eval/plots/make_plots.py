#!/usr/bin/env python3
"""从 results/*/summary.json 生成图表（骨架 v0.1）。

图表范围: 延迟分布、吞吐、切换次数（团队仓 eval/README.md）。
骨架模式下 summary.status=placeholder, 明确跳过绘图, 不生成看起来真实的假图。
真实数据到位后按需启用 matplotlib 出图。
"""

import argparse
import json
import os
import sys


def main():
    ap = argparse.ArgumentParser(description="Generate plots from summary.json")
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()

    path = os.path.join(args.dir, "summary.json")
    if not os.path.isfile(path):
        sys.stderr.write("missing %s\n" % path)
        return 2
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    if not data.get("measured"):
        sys.stdout.write(
            "  plots: skipped (summary.status=%s, measured=false); "
            "no chart generated from placeholder data\n" % data.get("status")
        )
        return 0

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        sys.stderr.write(
            "  plots: matplotlib not installed; install it on the analysis host "
            "or generate charts separately\n"
        )
        return 0

    metrics = data.get("metrics", {})
    latency_keys = [k for k in metrics if "p99_us" in k or "p50_us" in k]
    if latency_keys:
        labels, values = [], []
        for key in latency_keys:
            val = metrics[key].get("median")
            if val is not None:
                labels.append(key)
                values.append(val)
        if values:
            fig, ax = plt.subplots(figsize=(8, 4))
            ax.bar(labels, values, color="#4472c4")
            ax.set_ylabel("us")
            ax.set_title("Latency by baseline (median)")
            fig.tight_layout()
            out = os.path.join(args.dir, "latency.png")
            fig.savefig(out, dpi=120)
            plt.close(fig)
            sys.stdout.write("  plots -> %s\n" % out)

    return 0


if __name__ == "__main__":
    sys.exit(main())
