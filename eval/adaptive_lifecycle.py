#!/usr/bin/env python3
"""Judge one harness-planned adaptive Agent round and write lifecycle.json.

The harness starts the Agent without --steps and stops it with SIGTERM after
the workload finishes. Normal planned stop therefore has requested_windows
null; window coverage is checked against the windows the Agent actually ran.
Agent early exit, abnormal exit codes, failed decisions validation, missing
observations and invalid summaries stay rejected.
"""
import argparse
import json
import os
import sys

MIN_COVERAGE = 0.8


def _positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def evaluate(summary_path, alive, exit_code, validate_rc):
    reasons = []
    if not alive:
        reasons.append("Agent 在 workload 结束时已不在运行")
    if exit_code == 130:
        reasons.append("Agent interrupted (exit 130)")
    elif exit_code != 0:
        reasons.append("Agent failed (exit %d); see agent.stderr.log" % exit_code)
    if validate_rc != 0:
        reasons.append("validate decisions exited %d; see validate.log" % validate_rc)

    summary_ok = False
    summary_reasons = []
    windows = None
    requested = None
    try:
        with open(summary_path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except Exception as exc:
        summary_reasons.append("agent-summary.json missing or unreadable: %s" % exc)
    else:
        if not isinstance(doc, dict):
            summary_reasons.append("agent-summary.json is not an object")
            doc = {}
        else:
            if doc.get("schema_version") != "0.2":
                summary_reasons.append(
                    "schema_version=%r（需 0.2）" % doc.get("schema_version")
                )
            windows = doc.get("windows")
            dq = doc.get("data_quality")
            if not isinstance(dq, dict):
                summary_reasons.append("data_quality missing or not an object")
                dq = {}
            requested = dq.get("requested_windows")
            attempted = dq.get("attempted_windows")
            observed = dq.get("observed_windows")
            usable = dq.get("usable_windows")
            if not _positive_int(windows):
                summary_reasons.append("windows=%r, expected positive int" % (windows,))
            if attempted is not None and attempted != windows:
                summary_reasons.append(
                    "attempted_windows=%r != windows=%r" % (attempted, windows)
                )
            if requested is not None:
                summary_reasons.append(
                    "planned SIGTERM stop requires requested_windows=null, got %r"
                    % (requested,)
                )
            if not _positive_int(observed):
                summary_reasons.append(
                    "observed_windows=%r（观测缺失）" % (observed,)
                )
            elif _positive_int(windows) and observed < windows * MIN_COVERAGE:
                summary_reasons.append(
                    "observed_windows=%d/%d below %.2f coverage"
                    % (observed, windows, MIN_COVERAGE)
                )
            if not _positive_int(usable):
                summary_reasons.append(
                    "usable_windows=%r（无可用观测窗口）" % (usable,)
                )
            elif _positive_int(windows) and usable < windows * MIN_COVERAGE:
                summary_reasons.append(
                    "usable_windows=%d/%d below %.2f coverage"
                    % (usable, windows, MIN_COVERAGE)
                )
            if dq.get("reportable") is not True:
                summary_reasons.append("data_quality.reportable=%r" % (dq.get("reportable"),))
            if doc.get("failed") != 0:
                summary_reasons.append("failed=%r" % (doc.get("failed"),))
            if doc.get("degraded") is not False:
                summary_reasons.append("degraded=%r" % (doc.get("degraded"),))
            summary_ok = not summary_reasons
    reasons.extend(summary_reasons)

    if exit_code == 0:
        exit_status = "ok"
    elif exit_code == 130:
        exit_status = "interrupted"
    else:
        exit_status = "failed"
    return {
        "schema_version": "0.1",
        "round": None,
        "agent_profile": "config/profiles/l2.yaml",
        "agent_steps": None,
        "agent_stop": "sigterm_after_workload",
        "agent_alive_at_workload_end": bool(alive),
        "agent_exit_code": exit_code,
        "exit_status": exit_status,
        "validate_decisions_exit_code": validate_rc,
        "windows": windows,
        "requested_windows": requested,
        "summary_ok": summary_ok,
        "summary_reasons": summary_reasons,
        "round_status": "ok" if not reasons else "invalid",
        "invalid_reasons": reasons,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round-dir", required=True)
    parser.add_argument("--alive", type=int, choices=(0, 1), required=True)
    parser.add_argument("--exit-code", type=int, required=True)
    parser.add_argument("--validate-rc", type=int, required=True)
    args = parser.parse_args(argv)
    round_dir = args.round_dir.rstrip(os.sep)
    lifecycle = evaluate(
        os.path.join(round_dir, "agent-summary.json"),
        bool(args.alive),
        args.exit_code,
        args.validate_rc,
    )
    lifecycle["round"] = os.path.basename(round_dir)
    out = os.path.join(round_dir, "lifecycle.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(lifecycle, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    if lifecycle["invalid_reasons"]:
        print("invalid: " + "; ".join(lifecycle["invalid_reasons"]))
    else:
        print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
