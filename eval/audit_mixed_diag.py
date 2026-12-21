#!/usr/bin/env python3
"""Audit a single-use mixed A/B diagnostic bundle returned by mixed_ab.py.

The bundle is always non-formal. Exit codes:
  0  internally consistent and DIAGNOSTIC_ONLY (both A and B completed)
  1  internally consistent but BLOCKED
  2  evidence is incomplete or inconsistent
"""
import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

ALL = "0-15"
CLIENT = "0-9,12-15"
STALL = re.compile(r"runnable task stall|failed to run for|sched_ext.*(?:stall|watchdog|error)", re.I)
OPS_RE = re.compile(r"(SET|GET): [\d.]+ requests per second, p50=[\d.]+ msec")
SCRIPT_NAMES = ("mixed_ab.py", "cpu_placement.py", "rusty_window.py")
BIN_NAMES = ("scx_rusty", "redis-server", "redis-benchmark", "sysbench", "nginx", "taskset")


class Bundle:
    def __init__(self, path):
        self.path = Path(path)
        self._zip = None
        if self.path.is_dir():
            self._files = {p.relative_to(self.path).as_posix(): p
                           for p in sorted(self.path.rglob("*")) if p.is_file()}
        elif zipfile.is_zipfile(self.path):
            self._zip = zipfile.ZipFile(self.path)
            self._files = {n: n for n in self._zip.namelist() if not n.endswith("/")}
        else:
            raise ValueError("not a directory or zip: %s" % self.path)

    def names(self):
        return sorted(self._files)

    def has(self, name):
        return name in self._files

    def read_bytes(self, name):
        if self._zip is not None:
            return self._zip.read(name)
        return Path(self._files[name]).read_bytes()

    def read_text(self, name):
        return self.read_bytes(name).decode("utf-8", errors="replace")


def _load_json(bundle, name, errors):
    if not bundle.has(name):
        errors.append("missing file: " + name)
        return None
    try:
        return json.loads(bundle.read_text(name))
    except Exception as exc:
        errors.append("invalid JSON %s: %s" % (name, exc))
        return None


def _load_jsonl(bundle, name, errors, warnings):
    if not bundle.has(name):
        return None
    rows = []
    for lineno, line in enumerate(bundle.read_text(name).splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except Exception as exc:
            errors.append("invalid JSONL %s:%d: %s" % (name, lineno, exc))
    if not rows:
        warnings.append("empty JSONL: " + name)
    return rows


def _active(pair):
    return pair[0] == "enabled" and pair[1] in ("rusty", "scx_rusty")


def _state_pair(record):
    value = record.get("state")
    if isinstance(value, list) and len(value) == 2:
        return value[0], value[1] or ""
    return None


def _pair_ok(pair, is_b):
    return _active(pair) if is_b else pair == ("disabled", "")


def _diff_keys(left, right):
    return sorted(k for k in set(left) | set(right) if left.get(k) != right.get(k))


def _audit_fingerprint(label, before, after, completed, errors, warnings):
    if not isinstance(before, dict):
        errors.append("%s: before.json is not an object" % label)
        return None
    for key in ("boot", "source_base", "kernel"):
        if not before.get(key):
            errors.append("%s: fingerprint missing %s" % (label, key))
    if before.get("kernel") and not str(before["kernel"]).startswith("6.12.119"):
        errors.append("%s: kernel is not 6.12.119: %r" % (label, before.get("kernel")))
    scripts = before.get("scripts")
    if not isinstance(scripts, dict):
        errors.append("%s: fingerprint missing scripts" % label)
    else:
        for name in SCRIPT_NAMES:
            if not re.fullmatch(r"[0-9a-f]{64}", str(scripts.get(name, ""))):
                errors.append("%s: bad script hash for %s" % (label, name))
    binaries = before.get("binaries")
    if not isinstance(binaries, dict):
        errors.append("%s: fingerprint missing binaries" % label)
    else:
        for name in BIN_NAMES:
            entry = binaries.get(name)
            if not (isinstance(entry, list) and len(entry) == 2 and entry[0]
                    and re.fullmatch(r"[0-9a-f]{64}", str(entry[1]))):
                errors.append("%s: bad binary record for %s" % (label, name))
    governors = before.get("governors")
    if not isinstance(governors, dict):
        errors.append("%s: fingerprint missing governors" % label)
    else:
        for cpu in range(16):
            if governors.get("cpu%d" % cpu) != "performance":
                errors.append("%s: CPU%d governor is not performance" % (label, cpu))
    if before.get("no_turbo") not in ("0", "1"):
        errors.append("%s: bad no_turbo value %r" % (label, before.get("no_turbo")))
    for key in ("thp", "services"):
        if not isinstance(before.get(key), str) or not before[key].strip():
            errors.append("%s: fingerprint missing %s" % (label, key))
    if after is not None:
        if not isinstance(after, dict):
            if completed:
                errors.append("%s: after.json is not an object" % label)
            else:
                warnings.append("%s: incomplete trial has malformed after.json" % label)
        else:
            diff = _diff_keys(before, after)
            if diff:
                target = errors if completed else warnings
                target.append("%s: before/after fingerprint differs: %s" % (label, ", ".join(diff)))
    return before


def _audit_state(label, rows, is_b, completed, errors, warnings):
    pids = {}
    records = []
    for row in rows or []:
        if not isinstance(row, dict):
            errors.append("%s: non-object state record" % label)
            continue
        records.append(row)
        if row.get("name") in ("server", "client") and isinstance(row.get("pid"), int):
            pids[row["name"]] = row["pid"]
    pairs = []
    active_seen = False
    for row in records:
        pair = _state_pair(row)
        if pair is None:
            continue
        pairs.append(pair)
        if is_b:
            if _active(pair):
                active_seen = True
            elif pair != ("disabled", ""):
                if completed:
                    errors.append("%s: unexpected midway sched_ext %s" % (label, pair))
            elif active_seen and completed:
                errors.append("%s: sched_ext disabled after Rusty became active" % label)
        elif pair != ("disabled", "") and completed:
            errors.append("%s: unexpected sched_ext %s in A" % (label, pair))
    if not pairs and completed:
        errors.append("%s: no sched_ext state samples" % label)
    elif is_b and not active_seen and completed:
        errors.append("%s: B never observed enabled/rusty" % label)
    cleanup = [row for row in records if "cleanup" in row]
    error_rows = [row for row in records if "errors" in row]
    if not cleanup:
        (errors if completed else warnings).append("%s: missing cleanup record" % label)
    elif completed:
        for name, rc in (cleanup[-1].get("cleanup") or {}).items():
            if rc is None:
                errors.append("%s: process %s not reaped" % (label, name))
    if error_rows and error_rows[-1].get("errors") and completed:
        errors.append("%s: cleanup recorded errors: %s" % (label, error_rows[-1]["errors"]))
    if not pids:
        (errors if completed else warnings).append("%s: missing server/client pid records" % label)
    return pids, len(pairs)


def _masks(fp, errors):
    if not fp or "placement" not in fp:
        return ALL, CLIENT

    def expand(spec):
        result = set()
        for part in spec.split(","):
            if not re.fullmatch(r"[0-9]+(?:-[0-9]+)?", part):
                raise ValueError
            bounds = list(map(int, part.split("-")))
            if not 0 <= bounds[0] <= bounds[-1] < 16:
                raise ValueError
            result.update(range(bounds[0], bounds[-1]+1))
        return result

    try:
        plan = fp["placement"]
        server, client = plan["server"], plan["client"]
        left, right = expand(server), expand(client)
        if left & right:
            raise ValueError
        for cpu in left | right:
            group = expand(plan["siblings"][str(cpu)])
            if cpu not in group or group & (right if cpu in left else left):
                raise ValueError
        return server, client
    except (AttributeError, ValueError, TypeError, KeyError):
        errors.append("invalid placement or shared physical core")
        return ALL, CLIENT


def _audit_samples(label, rows, is_b, pids, errors, warnings, masks=(ALL, CLIENT)):
    if not rows:
        errors.append("%s: empty or missing samples/window.jsonl" % label)
        return {}
    header = next((r for r in rows if isinstance(r, dict) and "baseline" in r), None)
    if header is None:
        errors.append("%s: window.jsonl missing header" % label)
    else:
        if header.get("formal") is not False:
            errors.append("%s: window header formal is not false" % label)
        if header.get("baseline") != label.lower():
            errors.append("%s: window baseline is %r" % (label, header.get("baseline")))
    server_pid = pids.get("server")
    client_pid = pids.get("client")
    seen = set()
    bad_b = 0
    bad_a = 0
    sample_count = 0
    end_seen = False
    for row in rows:
        if not isinstance(row, dict):
            errors.append("%s: non-object window row" % label)
            continue
        if "end_ns" in row:
            end_seen = True
            continue
        if "ts_ns" not in row:
            continue
        sample_count += 1
        pair = (row.get("state"), row.get("ops") or "")
        if is_b:
            if not _active(pair):
                bad_b += 1
        else:
            if pair != ("disabled", ""):
                bad_a += 1
        for thread in row.get("threads", []):
            if not isinstance(thread, dict):
                continue
            pid = thread.get("pid")
            role = "server" if pid == server_pid else "client" if pid == client_pid else None
            if role is None:
                continue
            expected_mask = masks[0] if role == "server" else masks[1]
            if not _pair_ok(pair, is_b):
                errors.append("%s: %s sampled under wrong policy %s" % (label, role, pair))
            if thread.get("allowed") != expected_mask:
                errors.append("%s: %s sampled with allowed=%r, expected %s"
                              % (label, role, thread.get("allowed"), expected_mask))
            seen.add(role)
    if sample_count == 0:
        errors.append("%s: no samples in window.jsonl" % label)
    if seen != {"server", "client"}:
        errors.append("%s: missing server/client thread samples: %s" % (label, sorted(seen)))
    if is_b and bad_b:
        warnings.append("%s: %d window sample(s) not under Rusty (cleanup tail?)" % (label, bad_b))
    if not is_b and bad_a:
        errors.append("%s: %d window sample(s) not under disabled/EEVDF" % (label, bad_a))
    if not end_seen:
        warnings.append("%s: window.jsonl has no end record (sampler stopped by signal)" % label)
    return dict(samples=sample_count, seen=sorted(seen), bad_policy_samples=bad_b if is_b else bad_a)


def _audit_completed_trial(bundle, label, pids, errors, warnings):
    is_b = label == "B"
    info = {}
    required = ["kernel.log", "state.jsonl", "client.log", "client.jsonl", "samples/window.jsonl"]
    if is_b:
        required += ["scheduler.log", "rusty.log", "rusty.jsonl"]
    for name in required:
        if not bundle.has("%s/%s" % (label, name)):
            errors.append("%s: missing required file %s" % (label, name))
    kernel_name = "%s/kernel.log" % label
    if bundle.has(kernel_name):
        kern = bundle.read_text(kernel_name)
        if STALL.search(kern):
            errors.append("%s: stall marker found in kernel.log of completed trial" % label)
        info["kernel_stall_marker"] = bool(STALL.search(kern))
    client_name = "%s/client.log" % label
    if bundle.has(client_name):
        raw = bundle.read_text(client_name)
        found = sorted(set(m.group(1) for m in OPS_RE.finditer(raw)))
        missing = [op for op in ("SET", "GET") if op not in found]
        if missing:
            errors.append("%s: client.log missing %s" % (label, ",".join(missing)))
        info["client_ops"] = found
    client_jsonl = _load_jsonl(bundle, "%s/client.jsonl" % label, errors, warnings)
    if client_jsonl is not None:
        bad = [r for r in client_jsonl if not isinstance(r, dict)
               or not isinstance(r.get("received_ns"), int) or not isinstance(r.get("text"), str)]
        if bad:
            errors.append("%s: malformed client.jsonl entries" % label)
        info["client_chunks"] = len(client_jsonl)
    if is_b:
        log_name = "%s/rusty.log" % label
        if bundle.has(log_name):
            rusty_log = bundle.read_text(log_name)
            if "mig=" not in rusty_log:
                errors.append("%s: rusty.log missing mig= statistics" % label)
            info["rusty_stats"] = "mig=" in rusty_log
        sched_name = "%s/scheduler.log" % label
        if bundle.has(sched_name):
            sched = bundle.read_text(sched_name)
            if not sched.strip():
                errors.append("%s: empty scheduler.log" % label)
            elif "Rusty scheduler started" not in sched:
                warnings.append("%s: scheduler.log missing Rusty startup banner" % label)
        rusty_jsonl = _load_jsonl(bundle, "%s/rusty.jsonl" % label, errors, warnings)
        if rusty_jsonl is not None:
            bad = [r for r in rusty_jsonl if not isinstance(r, dict)
                   or not isinstance(r.get("received_ns"), int) or not isinstance(r.get("text"), str)]
            if bad:
                errors.append("%s: malformed rusty.jsonl entries" % label)
            info["rusty_chunks"] = len(rusty_jsonl)
    return info


def audit_package(path, code_dir=None):
    errors, warnings = [], []
    report: dict[str, Any] = dict(package=str(path), formal=False, diagnostic_status=None,
                                  completed=[], verdict="INVALID", errors=errors, warnings=warnings,
                                  labels={}, info={})
    try:
        bundle = Bundle(path)
    except Exception as exc:
        errors.append(str(exc))
        return report

    for name in bundle.names():
        parts = Path(name).parts
        if Path(name).is_absolute() or ".." in parts:
            errors.append("unsafe bundle path: " + name)
    top = sorted(set(Path(n).parts[0] for n in bundle.names()))
    for entry in top:
        if entry not in ("series.json", "A", "B"):
            errors.append("unexpected top-level entry: " + entry)
    for label in ("A", "B"):
        if not any(n.startswith(label + "/") for n in bundle.names()):
            warnings.append("trial directory missing: " + label)

    series = _load_json(bundle, "series.json", errors)
    if not isinstance(series, dict):
        if series is not None:
            errors.append("series.json is not an object")
        return report
    status = series.get("status")
    completed = series.get("completed")
    report["diagnostic_status"] = status
    if series.get("formal") is not False:
        errors.append("series.formal must be false")
    if status not in ("DIAGNOSTIC_ONLY", "BLOCKED"):
        errors.append("series.status is invalid: %r" % status)
    if completed not in ([], ["A"], ["A", "B"]):
        errors.append("series.completed must be a prefix of [A, B] without retry: %r" % completed)
        completed = completed if isinstance(completed, list) else []
    report["completed"] = list(completed)
    for key in series:
        if key not in ("formal", "status", "completed", "error"):
            warnings.append("series.json has extra field: " + key)
    if status == "DIAGNOSTIC_ONLY" and series.get("error"):
        errors.append("DIAGNOSTIC_ONLY series carries an error")

    fingerprints = {}
    for label in ("A", "B"):
        prefix = label + "/"
        present = any(n.startswith(prefix) for n in bundle.names())
        if not present:
            if label in completed:
                errors.append("%s: completed trial directory is missing" % label)
            continue
        is_b = label == "B"
        before = after = None
        if bundle.has(prefix + "before.json"):
            before = _load_json(bundle, prefix + "before.json", errors)
        elif label in completed:
            errors.append("%s: missing before.json" % label)
        if bundle.has(prefix + "after.json"):
            after = _load_json(bundle, prefix + "after.json", errors)
        elif label in completed:
            errors.append("%s: missing after.json" % label)
        else:
            warnings.append("%s: incomplete trial has no after.json" % label)
        result = None
        if bundle.has(prefix + "result.json"):
            result = _load_json(bundle, prefix + "result.json", errors)
            if isinstance(result, dict):
                if result.get("formal") is not False:
                    errors.append("%s: result.formal must be false" % label)
                if not isinstance(result.get("errors"), list):
                    errors.append("%s: result.errors must be a list" % label)
            else:
                errors.append("%s: result.json is not an object" % label)
        elif label in completed:
            errors.append("%s: missing result.json" % label)
        fp = (_audit_fingerprint(label, before, after, label in completed, errors, warnings)
              if before is not None else None)
        if fp is not None:
            fingerprints[label] = fp
        masks = _masks(fp, errors)
        label_info = dict(completed=label in completed)
        rows = _load_jsonl(bundle, prefix + "state.jsonl", errors, warnings)
        pids, state_count = _audit_state(
            label, rows, is_b, label in completed, errors, warnings)
        label_info.update(state_records=state_count, pids=pids)
        if label in completed:
            if isinstance(result, dict) and result.get("errors"):
                errors.append("%s: completed trial has result errors: %s" % (label, result["errors"]))
            if isinstance(rows, list):
                sample_rows = _load_jsonl(bundle, prefix + "samples/window.jsonl", errors, warnings)
                label_info.update(_audit_samples(label, sample_rows, is_b, pids, errors, warnings, masks))
            label_info.update(_audit_completed_trial(bundle, label, pids, errors, warnings))
        else:
            if isinstance(result, dict) and not result.get("errors"):
                errors.append("%s: incomplete trial has no recorded errors" % label)
            stall = False
            for name in ("kernel.log", "scheduler.log"):
                if bundle.has(prefix + name) and STALL.search(bundle.read_text(prefix + name)):
                    stall = True
            if stall:
                label_info["stall_marker"] = True
            if isinstance(result, dict) and result.get("errors"):
                label_info["trial_errors"] = result["errors"]
        report["labels"][label] = label_info

    if "A" in fingerprints and "B" in fingerprints:
        diff = _diff_keys(fingerprints["A"], fingerprints["B"])
        if diff:
            errors.append("A/B fingerprint differs: " + ", ".join(diff))
    elif completed == ["A", "B"]:
        errors.append("cannot compare A/B fingerprints: one is missing")
    if "A" in fingerprints:
        report["info"].update(
            boot=fingerprints["A"].get("boot"),
            kernel=fingerprints["A"].get("kernel"),
            source_base=fingerprints["A"].get("source_base"),
            scripts=fingerprints["A"].get("scripts"),
            binaries=fingerprints["A"].get("binaries"),
        )
        if code_dir is not None:
            root = Path(code_dir)
            for name, expected in (fingerprints["A"].get("scripts") or {}).items():
                path = root / name
                if not path.is_file():
                    errors.append("code-dir missing " + name)
                    continue
                actual = hashlib.sha256(path.read_bytes()).hexdigest()
                if actual != expected:
                    errors.append("%s: script hash mismatch with code-dir" % name)

    if status == "DIAGNOSTIC_ONLY":
        if completed != ["A", "B"]:
            errors.append("DIAGNOSTIC_ONLY requires completed=[A, B]")
        if series.get("error"):
            errors.append("DIAGNOSTIC_ONLY must not have series.error")
    elif status == "BLOCKED":
        trial_errors = []
        for label in ("A", "B"):
            prefix = label + "/result.json"
            if bundle.has(prefix):
                try:
                    obj = json.loads(bundle.read_text(prefix))
                    if isinstance(obj, dict) and obj.get("errors"):
                        trial_errors.append(label)
                except Exception:
                    pass
        if not series.get("error") and not trial_errors:
            errors.append("BLOCKED has no recorded error")

    if errors:
        report["verdict"] = "INVALID"
    elif status == "DIAGNOSTIC_ONLY":
        report["verdict"] = "DIAGNOSTIC_ONLY"
    else:
        report["verdict"] = "BLOCKED"
    return report


def render_text(report):
    lines = [
        "verdict: %s (formal=false)" % report["verdict"],
        "diagnostic_status: %s" % report.get("diagnostic_status"),
        "completed: %s" % ", ".join(report.get("completed", [])) if report.get("completed") else "completed: -",
        "errors: %d  warnings: %d" % (len(report["errors"]), len(report["warnings"])),
    ]
    for item in report["errors"]:
        lines.append("  ERROR: " + item)
    for item in report["warnings"]:
        lines.append("  WARN:  " + item)
    for label in ("A", "B"):
        info = report.get("labels", {}).get(label)
        if info:
            lines.append("  %s: %s" % (label, json.dumps(info, ensure_ascii=False, sort_keys=True)))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", help="ace-mixed-*.zip or extracted directory")
    parser.add_argument("--json", action="store_true", help="print the full JSON report")
    parser.add_argument("--out", help="also write the JSON report to this path")
    parser.add_argument("--code-dir", help="compare recorded script hashes against this directory")
    args = parser.parse_args(argv)
    report = audit_package(args.package, code_dir=args.code_dir)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_text(report))
    if report["verdict"] == "INVALID":
        return 2
    if report["verdict"] == "BLOCKED":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
