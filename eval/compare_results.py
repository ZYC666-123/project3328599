#!/usr/bin/env python3
"""Aggregate measured result directories into a cross-baseline comparison.

Only internally consistent, reportable main-data (L2-bare) directories are
included. Appendix runs, placeholders, incomplete reps and unreportable adaptive
rounds are listed under "excluded" instead of being silently mixed in.

Exit codes:
  0  COMPLETE (all 3 workloads x 3 modes present, no consistency errors)
  1  PARTIAL  (some valid cells present, but matrix is incomplete)
  2  INVALID / NO_DATA (consistency error, duplicate cell, or nothing usable)
"""
import argparse
import csv
import json
import sys
from pathlib import Path

MODES = ("a", "b", "adaptive")
WORKLOADS = ("latency", "throughput", "mixed")
MODE_LABELS = {"a": "A 默认 EEVDF", "b": "B 固定 scx_rusty", "adaptive": "自适应"}
DIRECTIONS = {
    "p50_us": "lower", "p99_us": "lower", "p999_us": "lower",
    "error_rate": "lower", "socket_timeout_count": "lower", "duration_s": "lower",
    "redis_p50_us": "lower", "throughput_eps": "higher",
    "requests": "context", "cpu_util": "context", "cpu_busy_cores": "context",
    "cpuset_cores": "context", "total_cores": "context", "jobs": "context",
    "ctx_switch_count": "context", "elapsed_s": "context", "redis_elapsed_s": "context",
}
ENV_FIELDS = ("kernel", "distro", "cpuset", "profile", "cpu_count_logical",
              "cpu_governor", "cpu_turbo", "kernel_cmdline", "system_state",
              "tool_versions", "nginx_config", "mixed_placement")


def read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _true(value):
    return value is True or str(value).strip().lower() == "true"


def _mode_from(dirname, summary, fp):
    policy = fp.get("policy_or_adaptive")
    if policy == "adaptive" or dirname.endswith("-adaptive"):
        return "adaptive"
    if isinstance(policy, str):
        if policy.startswith("b-"):
            return "b"
        if policy.startswith("a-"):
            return "a"
    baseline = summary.get("baseline")
    if baseline == "b":
        return "b"
    if baseline == "a":
        return "a"
    return None


def _eligible(dirpath, summary, fp, expected_reps, expected_profile):
    reasons = []
    if summary.get("measured") is not True or summary.get("status") != "measured":
        reasons.append("not a measured result (status=%r, measured=%r)"
                       % (summary.get("status"), summary.get("measured")))
    if summary.get("appendix") is True or summary.get("baseline") == "c":
        reasons.append("appendix/compatibility result, not main data")
    if summary.get("profile") != expected_profile:
        reasons.append("profile=%r, expected %r" % (summary.get("profile"), expected_profile))
    if fp.get("profile") is not None and fp.get("profile") != expected_profile:
        reasons.append("envelope profile=%r, expected %r" % (fp.get("profile"), expected_profile))
    reps_expected = summary.get("reps_expected")
    reps_found = summary.get("reps_found")
    if reps_expected != expected_reps or reps_found != expected_reps:
        reasons.append("reps expected/found=%r/%r, need %d/%d"
                       % (reps_expected, reps_found, expected_reps, expected_reps))
    if summary.get("reps_excluded_invalid"):
        reasons.append("excluded invalid reps: %s" % summary.get("reps_excluded_invalid"))
    if not _true((summary.get("fixed_vars") or {}).get("applied")):
        reasons.append("fixed_vars.applied=%r"
                       % (summary.get("fixed_vars") or {}).get("applied"))
    workload = summary.get("workload")
    if workload not in WORKLOADS:
        reasons.append("unsupported workload=%r" % workload)
    mode = _mode_from(dirpath.name, summary, fp)
    if mode is None:
        reasons.append("cannot determine mode from baseline/policy")
    if mode == "adaptive":
        if summary.get("reportable") is not True:
            reasons.append("adaptive reportable=%r" % summary.get("reportable"))
        if summary.get("degraded") is not False:
            reasons.append("adaptive degraded=%r" % summary.get("degraded"))
        if summary.get("failed") != 0:
            reasons.append("adaptive failed=%r" % summary.get("failed"))
        if summary.get("agent_invalid_rounds"):
            reasons.append("agent invalid rounds: %s" % summary.get("agent_invalid_rounds"))
        if summary.get("agent_data_quality") == "invalid":
            reasons.append("agent_data_quality=invalid")
    return reasons, mode


def _load_metrics(summary, workload):
    out = {}
    for key, item in (summary.get("metrics") or {}).items():
        if not isinstance(item, dict):
            continue
        if key.startswith(workload + "."):
            name = key[len(workload) + 1:]
        else:
            name = key
        if item.get("median") is None:
            continue
        out[name] = {
            "median": item.get("median"),
            "iqr": item.get("iqr"),
            "n": item.get("n"),
            "values": item.get("values"),
        }
    return out


def discover(paths):
    dirs = []
    for raw in paths:
        p = Path(raw)
        if (p / "summary.json").is_file():
            dirs.append(p)
        elif p.is_dir():
            dirs.extend(sorted(x.parent for x in p.glob("*/summary.json")))
    seen, unique = set(), []
    for d in dirs:
        key = d.resolve()
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def build_report(paths, expected_reps=5, expected_profile="l2-bare"):
    errors, warnings = [], []
    excluded = []
    included = []
    candidates = discover(paths)
    if not candidates:
        warnings.append("no result directories with summary.json found")
    for dirpath in candidates:
        rel = str(dirpath)
        try:
            summary = read_json(dirpath / "summary.json")
        except Exception as exc:
            excluded.append(dict(path=rel, reasons=["invalid summary.json: %s" % exc]))
            continue
        if not isinstance(summary, dict):
            excluded.append(dict(path=rel, reasons=["summary.json is not an object"]))
            continue
        fp_path = dirpath / "env-fingerprint.json"
        if not fp_path.is_file():
            excluded.append(dict(path=rel, reasons=["missing env-fingerprint.json"]))
            continue
        try:
            fp = read_json(fp_path)
        except Exception as exc:
            excluded.append(dict(path=rel, reasons=["invalid env-fingerprint.json: %s" % exc]))
            continue
        if not isinstance(fp, dict):
            excluded.append(dict(path=rel, reasons=["env-fingerprint.json is not an object"]))
            continue
        reasons, mode = _eligible(dirpath, summary, fp, expected_reps, expected_profile)
        if reasons:
            excluded.append(dict(path=rel, reasons=reasons))
            continue
        workload = summary["workload"]
        metrics = _load_metrics(summary, workload)
        if not metrics:
            excluded.append(dict(path=rel, reasons=["no numeric metrics in summary.json"]))
            continue
        if mode == "adaptive":
            if summary.get("agent_data_quality") == "warn":
                warnings.append("adaptive %s quality=warn: %s"
                                % (workload, summary.get("agent_data_quality_reasons")))
            elif summary.get("agent_data_quality") is None:
                warnings.append("adaptive %s missing agent_data_quality" % workload)
        included.append(dict(path=rel, workload=workload, mode=mode, summary=summary,
                             fp=fp, metrics=metrics))

    errors.extend(_environment_errors(included, warnings))
    cells = {}
    for entry in included:
        key = (entry["workload"], entry["mode"])
        cells.setdefault(key, []).append(entry)
    for key, entries in sorted(cells.items()):
        if len(entries) > 1:
            errors.append("duplicate result for %s/%s: %s"
                          % (key[0], key[1], ", ".join(e["path"] for e in entries)))
    single = {key: entries[0] for key, entries in cells.items() if len(entries) == 1}
    missing = [dict(workload=w, mode=m) for w in WORKLOADS for m in MODES
               if (w, m) not in single]
    if not single and not errors and included:
        warnings.append("all candidate directories were excluded as unreportable")

    comparisons = []
    for workload in WORKLOADS:
        for mode in MODES:
            entry = single.get((workload, mode))
            if not entry:
                continue
            for name, stat in sorted(entry["metrics"].items()):
                if not any(r["workload"] == workload and r["metric"] == name
                           for r in comparisons):
                    comparisons.append(dict(workload=workload, metric=name, modes={}))
                row = next(r for r in comparisons
                           if r["workload"] == workload and r["metric"] == name)
                row["modes"][mode] = stat
    for row in comparisons:
        _add_comparison(row, single.get((row["workload"], "a")))
        for mode in MODES:
            if row["modes"].get(mode) and row["modes"][mode].get("n") != expected_reps:
                warnings.append("%s.%s %s has n=%r, expected %d"
                                % (row["workload"], row["metric"], mode,
                                   row["modes"][mode].get("n"), expected_reps))

    cell_out = {}
    for (workload, mode), entry in sorted(single.items()):
        cell_out.setdefault(workload, {})[mode] = dict(
            path=entry["path"],
            metrics=entry["metrics"],
            fingerprint={k: entry["fp"].get(k) for k in
                         ("kernel", "distro", "cpuset", "profile", "policy_or_adaptive",
                          "cpu_governor", "cpu_turbo", "scx_version", "system_state",
                          "nginx_config")},
            adaptive=dict(reportable=entry["summary"].get("reportable"),
                          switch_count=entry["summary"].get("switch_count"),
                          degradation_rate=entry["summary"].get("degradation_rate"),
                          degraded=entry["summary"].get("degraded"),
                          failed=entry["summary"].get("failed"),
                          data_quality=entry["summary"].get("agent_data_quality"),
                          data_quality_reasons=entry["summary"].get("agent_data_quality_reasons"))
            if mode == "adaptive" else None,
        )
    if errors:
        verdict = "INVALID"
    elif not single:
        verdict = "NO_DATA"
    elif not missing:
        verdict = "COMPLETE"
    else:
        verdict = "PARTIAL"
    return dict(
        schema_version="0.1",
        expected_reps=expected_reps,
        expected_profile=expected_profile,
        verdict=verdict,
        included=[dict(path=e["path"], workload=e["workload"], mode=e["mode"]) for e in included],
        excluded=excluded,
        missing=missing,
        errors=errors,
        warnings=warnings,
        cells=cell_out,
        comparisons=comparisons,
    )


def _environment_errors(included, warnings):
    errors = []
    if not included:
        return errors
    for field in ("kernel", "distro", "cpuset", "profile"):
        values = {json.dumps(e["fp"].get(field), ensure_ascii=False, sort_keys=True)
                  for e in included if field in e["fp"]}
        if len(values) > 1:
            errors.append("environment drift: %s differs across result directories" % field)
        if any(field not in e["fp"] or e["fp"].get(field) in (None, "") for e in included):
            errors.append("env-fingerprint missing core field: %s" % field)
    for field in ENV_FIELDS:
        present = [e for e in included if field in e["fp"]]
        if not present:
            continue
        values = {json.dumps(e["fp"].get(field), ensure_ascii=False, sort_keys=True)
                  for e in present}
        if len(values) > 1:
            errors.append("environment drift: %s differs across result directories" % field)
        if len(present) < len(included):
            warnings.append("env-fingerprint missing %s in %d result(s)"
                            % (field, len(included) - len(present)))
    for e in included:
        fp = e["fp"]
        if fp.get("cpu_governor") not in (None, "performance"):
            errors.append("env-fingerprint %s: governor=%r" % (e["path"], fp.get("cpu_governor")))
        if fp.get("cpu_turbo") not in (None, "off"):
            errors.append("env-fingerprint %s: turbo=%r" % (e["path"], fp.get("cpu_turbo")))
    return errors


def _direction(metric):
    return DIRECTIONS.get(metric, "context")


def _add_comparison(row, a_entry):
    row["direction"] = _direction(row["metric"])
    a = row["modes"].get("a")
    a_med = a.get("median") if a else None
    a_iqr = a.get("iqr") if a else None
    row["noise_floor"] = dict(
        source="baseline_a_iqr",
        iqr=a_iqr,
        relative_iqr=(round(a_iqr / abs(a_med), 6)
                      if isinstance(a_iqr, (int, float)) and a_med else None),
    )
    row["comparisons"] = {}
    for mode in ("b", "adaptive"):
        stat = row["modes"].get(mode)
        if not stat or not isinstance(a_med, (int, float)) or not isinstance(stat.get("median"), (int, float)):
            continue
        delta = stat["median"] - a_med
        pct = round(100.0 * delta / a_med, 2) if a_med != 0 else None
        direction = row["direction"]
        better = None
        if direction == "lower":
            better = delta < 0
        elif direction == "higher":
            better = delta > 0
        beyond = None
        if isinstance(a_iqr, (int, float)) and direction != "context":
            beyond = abs(delta) > abs(a_iqr)
        row["comparisons"][mode] = dict(
            delta=delta,
            pct=pct,
            better_than_a=better,
            beyond_baseline_iqr=beyond,
            baseline_a_iqr=a_iqr,
        )


def _fmt_stat(stat):
    if not stat:
        return "-"
    med = stat.get("median")
    iqr = stat.get("iqr")
    n = stat.get("n")
    med_s = "%.6g" % med if isinstance(med, (int, float)) else str(med)
    if isinstance(iqr, (int, float)):
        return "%s (IQR %.4g, n=%s)" % (med_s, iqr, n)
    return "%s (n=%s)" % (med_s, n)


def _fmt_vs(comp):
    if not comp:
        return "-"
    pct = comp.get("pct")
    delta = comp.get("delta")
    pct_s = ("%+.2f%%" % pct) if isinstance(pct, (int, float)) else "n/a"
    beyond = comp.get("beyond_baseline_iqr")
    mark = "yes" if beyond else "no" if beyond is False else "n/a"
    return "%s (Δ=%+.6g, >A_IQR=%s)" % (pct_s, delta, mark)


def render_markdown(report):
    lines = [
        "# ACE 性能对比汇总",
        "",
        "- verdict: **%s**" % report["verdict"],
        "- expected reps: %d; profile: %s" % (report["expected_reps"], report["expected_profile"]),
        "- included: %d; excluded: %d; missing cells: %d"
        % (len(report["included"]), len(report["excluded"]), len(report["missing"])),
    ]
    if report["errors"]:
        lines += ["", "## 一致性问题（必须处理）", ""]
        lines += ["- " + e for e in report["errors"]]
    if report["warnings"]:
        lines += ["", "## 警告", ""]
        lines += ["- " + w for w in report["warnings"]]
    if report["excluded"]:
        lines += ["", "## 未纳入目录", ""]
        for item in report["excluded"]:
            lines.append("- `%s`: %s" % (item["path"], "; ".join(item["reasons"])))
    if report["missing"]:
        lines += ["", "## 缺失组合", ""]
        lines.append("- " + ", ".join("%s/%s" % (m["workload"], m["mode"])
                                      for m in report["missing"]))
    if report["comparisons"]:
        lines += [
            "", "## 对比表（中位数与 IQR；噪声底取基线 A 的 IQR）", "",
            "| 负载 | 指标 | 方向 | A 默认 | B 固定 Rusty | 自适应 | B vs A | 自适应 vs A |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for row in report["comparisons"]:
            modes = row["modes"]
            cells = [
                row["workload"], row["metric"], row["direction"],
                _fmt_stat(modes.get("a")), _fmt_stat(modes.get("b")),
                _fmt_stat(modes.get("adaptive")),
                _fmt_vs(row["comparisons"].get("b")),
                _fmt_vs(row["comparisons"].get("adaptive")),
            ]
            lines.append("| " + " | ".join(cells) + " |")
        lines += [
            "",
            "说明：`>A_IQR` 表示与基线 A 中位数之差绝对值超过基线 A 的 IQR；"
            "`direction=context` 的指标仅作口径/趋势参考，不判定优劣。"
            "该表只汇总通过自检的目录，不替代人工审计；未完成全部 9 个组合前 `verdict` 为 PARTIAL。",
        ]
    return "\n".join(lines) + "\n"


def render_csv(report, fh):
    writer = csv.writer(fh)
    writer.writerow(["workload", "metric", "direction", "mode", "median", "iqr", "n",
                     "vs_a_delta", "vs_a_pct", "better_than_a",
                     "beyond_baseline_iqr", "baseline_a_iqr"])
    for row in report["comparisons"]:
        for mode in MODES:
            stat = row["modes"].get(mode)
            if not stat:
                continue
            comp = row["comparisons"].get(mode)
            writer.writerow([
                row["workload"], row["metric"], row["direction"], mode,
                stat.get("median"), stat.get("iqr"), stat.get("n"),
                comp.get("delta") if comp else "", comp.get("pct") if comp else "",
                comp.get("better_than_a") if comp else "",
                comp.get("beyond_baseline_iqr") if comp else "",
                (comp or {}).get("baseline_a_iqr", row["noise_floor"].get("iqr")),
            ])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", default=["results"],
                        help="results root or one/more result directories")
    parser.add_argument("--out", help="write comparison.json/.md/.csv into this directory")
    parser.add_argument("--expected-reps", type=int, default=5)
    parser.add_argument("--profile", default="l2-bare")
    parser.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    args = parser.parse_args(argv)
    report = build_report(args.paths or ["results"], expected_reps=args.expected_reps,
                          expected_profile=args.profile)
    md = render_markdown(report)
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "comparison.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (out / "comparison.md").write_text(md, encoding="utf-8")
        with (out / "comparison.csv").open("w", encoding="utf-8", newline="") as fh:
            render_csv(report, fh)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else md, end="")
    if report["verdict"] == "COMPLETE":
        return 0
    if report["verdict"] == "PARTIAL":
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
