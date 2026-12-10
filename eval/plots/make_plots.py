#!/usr/bin/env python3
"""从 results/*/summary.json 生成图表。

图表范围（团队仓 eval/README.md）:
  1. latency.png    延迟分位中位数（p50 / p99 / p999）
  2. throughput.png 各 workload 吞吐或耗时指标
  3. switch.png     切换次数 / 退化率（仅自适应运行）

真实性与降级约定:
  - summary.status != measured 时跳过绘图，不生成任何图，避免把占位数据画成"结果"。
  - matplotlib 缺失时明确提示并以 0 退出（不改主流程成败），不伪造图片。
  - 图中标题与轴标签使用中文；无中文字体时自动回退英文标签，避免乱码方块。
"""

import argparse
import json
import os
import sys

# 只列真正含中文字形的字体。不能把 DejaVu Sans 之类的西文字体放进来，
# 否则 pick_font() 会误判"有中文字体"，导致图中出现方块。
CJK_CANDIDATES = [
    "Noto Sans CJK SC", "Noto Sans SC", "WenQuanYi Zen Hei",
    "Source Han Sans SC", "Microsoft YaHei", "SimHei",
]


def pick_font(plt):
    """返回可渲染中文的字体名；一个都没有则返回 None（调用方改用英文标签）。"""
    from matplotlib import font_manager
    available = {f.name for f in font_manager.fontManager.ttflist}
    for name in CJK_CANDIDATES:
        if name in available:
            return name
    return None


def save(fig, path):
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    import matplotlib.pyplot as plt
    plt.close(fig)
    sys.stdout.write("  plots -> %s\n" % path)


def plot_latency(plt, metrics, out_dir, font):
    keys = ["p50_us", "p99_us", "p999_us"]
    pairs = []
    for k in keys:
        for mkey, mval in metrics.items():
            if mkey.endswith("." + k) and mval.get("median") is not None:
                wl = mkey.split(".")[0]
                pairs.append((wl, k, mval["median"], mval.get("iqr")))
    if not pairs:
        return None

    labels, values, errs = [], [], []
    for wl, k, val, iqr in pairs:
        labels.append("%s\n%s" % (wl, k))
        values.append(val)
        errs.append(iqr or 0)

    fig, ax = plt.subplots(figsize=(8, 4.2))
    ax.bar(range(len(values)), values, yerr=errs, capsize=3, color="#4472c4")
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, fontsize=8)
    ax.set_ylabel("微秒 (us)" if font else "microseconds")
    ax.set_title("唤醒/请求延迟分位（中位数 ± IQR）" if font
                 else "Latency percentiles (median +/- IQR)")
    out = os.path.join(out_dir, "latency.png")
    save(fig, out)
    return out


def plot_throughput(plt, metrics, out_dir, font):
    # (中文标签, 英文标签) 成对给出，无中文字体时用英文，而不是把中文转成空串。
    pairs = []
    for mkey, mval in metrics.items():
        if not mkey.startswith("throughput."):
            continue
        if mkey.endswith(".duration_s") and mval.get("median") is not None:
            pairs.append(("编译总耗时", "build time (s)", mval["median"], mval.get("iqr")))
        if mkey.endswith(".cpu_util") and mval.get("median") is not None:
            pairs.append(("CPU 利用率", "CPU util (%)", mval["median"], mval.get("iqr")))
    if not pairs:
        return None

    labels = [p[0] if font else p[1] for p in pairs]
    values = [p[2] for p in pairs]
    errs = [p[3] or 0 for p in pairs]

    fig, ax = plt.subplots(figsize=(7, 4))
    ax.bar(range(len(values)), values, yerr=errs, capsize=3, color="#ed7d31")
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, fontsize=9)
    ax.set_title("吞吐型负载指标（中位数 ± IQR）" if font
                 else "Throughput metrics (median +/- IQR)")
    out = os.path.join(out_dir, "throughput.png")
    save(fig, out)
    return out


def plot_switch(plt, data, out_dir, font):
    switch = data.get("switch_count")
    deg = data.get("degradation_rate")
    if switch is None and deg is None:
        return None

    labels, values = [], []
    if switch is not None:
        labels.append("成功切换次数" if font else "switches")
        values.append(switch)
    if deg is not None:
        labels.append("退化率" if font else "degradation_rate")
        values.append(deg)

    fig, ax = plt.subplots(figsize=(6, 3.6))
    ax.bar(labels, values, color="#70ad47")
    ax.set_title("自适应运行统计" if font else "Adaptive run stats")
    for i, v in enumerate(values):
        ax.text(i, v, "%.4g" % v, ha="center", va="bottom", fontsize=9)
    out = os.path.join(out_dir, "switch.png")
    save(fig, out)
    return out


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
            "  plots: matplotlib not installed (pip install matplotlib); "
            "summary.json is still valid, charts skipped\n"
        )
        return 0

    font = pick_font(plt)
    if font:
        plt.rcParams["font.sans-serif"] = [font]
        plt.rcParams["axes.unicode_minus"] = False

    metrics = data.get("metrics", {})
    made = []
    for fn in (lambda: plot_latency(plt, metrics, args.dir, font),
               lambda: plot_throughput(plt, metrics, args.dir, font),
               lambda: plot_switch(plt, data, args.dir, font)):
        res = fn()
        if res:
            made.append(res)

    if not made:
        sys.stdout.write("  plots: no measurable metric available, nothing drawn\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
