# SPDX-License-Identifier: Apache-2.0
"""agentctl — CLI for running and inspecting the adaptive scheduling agent."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from dataclasses import asdict
from pathlib import Path

from .backend import BackendError, backend_from_spec
from .decisions import DecisionLog, replay
from .loop import AgentLoop
from .profile import (
    backend_from_profile,
    decisions_path,
    degradation_from_profile,
    interval_ms,
    load_profile,
    observer_from_profile,
    resource_control_from_profile,
    router_config_from_profile,
    router_from_profile,
    verification_from_profile,
)
from .skills import SkillError, find_skill, load_skills, run_skill
from .summary import (
    SCHEMA_VERSION as SUMMARY_SCHEMA_VERSION,
    build_data_quality,
    observer_diagnostics,
    summary_path_for_log,
)
from .tools import TOOL_GROUPS, ToolContext, ToolError, default_registry
from .validation import validate_decisions, validate_observations


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentctl", description="ACE scheduling agent")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the observe/route/apply loop")
    run.add_argument("--profile", required=True)
    run.add_argument(
        "--steps",
        type=int,
        help="stop after N loop windows (empty reads included)",
    )
    run.add_argument("--interval", type=float, help="seconds between windows (default from profile)")
    run.add_argument("--log", help="override decisions.jsonl path")
    run.add_argument(
        "--summary-json",
        help="write a machine-readable run summary here "
        "(default: agent-summary.json beside --log)",
    )
    run.add_argument("--backend", help="override backend spec: mock | unix:///path | http://host:port")
    run.add_argument("--quiet", action="store_true")

    status = sub.add_parser("status", help="query policy_service")
    status.add_argument("--backend", default="mock")

    policies = sub.add_parser("policies", help="list available policies")
    policies.add_argument("--backend", default="mock")

    apply_cmd = sub.add_parser("apply", help="apply a policy manually")
    apply_cmd.add_argument("policy")
    apply_cmd.add_argument("--params", default="{}", help="JSON object")
    apply_cmd.add_argument("--backend", default="mock")

    unload = sub.add_parser("unload", help="unload the current policy")
    unload.add_argument("--backend", default="mock")

    replay_cmd = sub.add_parser("replay", help="replay decisions.jsonl through the router")
    replay_cmd.add_argument("path")
    replay_cmd.add_argument("--profile", required=True)
    replay_cmd.add_argument(
        "--compare",
        choices=("policy", "class"),
        default="policy",
        help="which replay result controls the exit code (default: policy)",
    )

    tools_cmd = sub.add_parser("tools", help="inspect the standardised tool registry")
    tools_sub = tools_cmd.add_subparsers(dest="action", required=True)
    tools_list = tools_sub.add_parser("list", help="list tools by group")
    tools_list.add_argument("--group", choices=TOOL_GROUPS)
    tools_list.add_argument("--json", action="store_true")
    tools_show = tools_sub.add_parser("show", help="print one tool contract")
    tools_show.add_argument("name")

    skill_cmd = sub.add_parser("skill", help="list, inspect or run YAML skills")
    skill_sub = skill_cmd.add_subparsers(dest="action", required=True)
    skill_list = skill_sub.add_parser("list", help="list skills in a directory")
    skill_list.add_argument("--dir", default="config/skills")
    skill_show = skill_sub.add_parser("show", help="print one skill definition")
    skill_show.add_argument("name")
    skill_show.add_argument("--dir", default="config/skills")
    skill_run = skill_sub.add_parser("run", help="execute a skill once")
    skill_run.add_argument("name")
    skill_run.add_argument("--profile", required=True)
    skill_run.add_argument("--dir", default="config/skills")
    skill_run.add_argument("--input", action="append", default=[], metavar="KEY=VALUE")
    skill_run.add_argument("--backend", help="override backend spec")

    validate_cmd = sub.add_parser("validate", help="validate observation/decision JSONL files")
    validate_sub = validate_cmd.add_subparsers(dest="kind", required=True)
    validate_obs = validate_sub.add_parser("observations", help="validate 1 Hz observation JSONL")
    validate_obs.add_argument("path")
    validate_obs.add_argument("--json", action="store_true")
    validate_obs.add_argument(
        "--require-cgroups",
        action="store_true",
        help="fail records with an empty cgroups array (workload_scope gate)",
    )
    validate_obs.add_argument(
        "--cgroup-name",
        help="require a cgroups entry with this name (implies --require-cgroups)",
    )
    validate_dec = validate_sub.add_parser("decisions", help="validate decision JSONL")
    validate_dec.add_argument("path")
    validate_dec.add_argument("--json", action="store_true")

    return parser


def _print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _install_reload_handler(loop: AgentLoop):
    """Turn SIGHUP into a reload request; returns the previous handler."""
    if not hasattr(signal, "SIGHUP"):
        return None
    try:
        previous = signal.getsignal(signal.SIGHUP)
        signal.signal(signal.SIGHUP, lambda _signum, _frame: loop.request_reload())
    except (ValueError, OSError):
        return None
    return previous


def _restore_reload_handler(previous) -> None:
    if previous is None:
        return
    try:
        signal.signal(signal.SIGHUP, previous)
    except (ValueError, OSError):
        pass


def _install_stop_handlers(loop: AgentLoop) -> dict:
    """Turn SIGTERM/SIGINT into a loop stop request; return previous handlers."""

    def handler(signum, _frame) -> None:
        try:
            name = signal.Signals(signum).name
        except ValueError:
            name = str(signum)
        loop.request_stop(name)

    previous: dict = {}
    for name in ("SIGTERM", "SIGINT"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, handler)
        except (ValueError, OSError):
            previous.pop(signum, None)
    return previous


def _restore_stop_handlers(previous: dict) -> None:
    for signum, handler in previous.items():
        try:
            signal.signal(signum, handler)
        except (ValueError, OSError):
            pass


def _load_reload_settings(profile_path: str):
    """Re-read the profile and return the settings the loop can swap in-place."""
    fresh = load_profile(profile_path)
    return router_config_from_profile(fresh), verification_from_profile(fresh)


def _validate_router_policies(router, backend) -> None:
    """Catch a profile/backend policy mismatch before the loop starts."""
    try:
        policies = backend.list_policies()
    except BackendError as exc:
        print(f"agentctl: cannot verify router policies: {exc}", file=sys.stderr)
        return
    available = {policy.name for policy in policies}
    if available:
        router.validate_policies(available)


def _cmd_run(args) -> int:
    profile = load_profile(args.profile)
    backend = backend_from_spec(args.backend) if args.backend else backend_from_profile(profile)
    log_path = decisions_path(profile, args.log)
    router = router_from_profile(profile)
    _validate_router_policies(router, backend)

    def reload_settings():
        return _load_reload_settings(args.profile)

    observer = observer_from_profile(profile)
    loop = AgentLoop(
        backend=backend,
        observer=observer,
        router=router,
        log=DecisionLog(log_path),
        interval_ms=interval_ms(profile),
        echo=not args.quiet,
        degradation=degradation_from_profile(profile),
        verification=verification_from_profile(profile),
        reload_loader=reload_settings,
    )
    started_ts = time.time_ns() // 1_000_000
    started_mono = time.monotonic()
    previous_reload = _install_reload_handler(loop)
    previous_stop = _install_stop_handlers(loop)
    try:
        stats = loop.run(steps=args.steps, interval_s=args.interval)
    finally:
        _restore_stop_handlers(previous_stop)
        _restore_reload_handler(previous_reload)
    finished_ts = time.time_ns() // 1_000_000
    duration_ms = int((time.monotonic() - started_mono) * 1000)

    summary_target = args.summary_json
    if summary_target is None and args.log:
        summary_target = str(summary_path_for_log(log_path))

    if summary_target:
        backend_config = profile.get("backend") or {}
        observer_config = profile.get("observer") or {}
        quality = build_data_quality(stats, observer_diagnostics(observer))
        summary = {
            "schema_version": SUMMARY_SCHEMA_VERSION,
            "profile": str(args.profile),
            "backend": args.backend or str(backend_config.get("kind", "mock")),
            "observer": str(observer_config.get("kind", "simulated")),
            "decisions_log": str(log_path),
            "started_ts": started_ts,
            "finished_ts": finished_ts,
            "duration_ms": duration_ms,
            "windows": stats.windows,
            "decisions": stats.decisions,
            "applied": stats.applied,
            "failed": stats.failed,
            "rollbacks": stats.rollbacks,
            "noops": stats.noops,
            "learning_updates": stats.learning_updates,
            "degraded": stats.degraded,
            "data_quality": quality,
        }
        summary_path = Path(summary_target)
        try:
            summary_path.parent.mkdir(parents=True, exist_ok=True)
            summary_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            print(f"agentctl: cannot write summary {summary_path}: {exc}", file=sys.stderr)
            return 2

    print(
        f"[ace] windows={stats.windows} decisions={stats.decisions} "
        f"applied={stats.applied} failed={stats.failed} "
        f"rollbacks={stats.rollbacks} noops={stats.noops} "
        f"learning_updates={stats.learning_updates} degraded={stats.degraded}"
    )
    if loop.stop_requested:
        reason = loop.stop_reason or "requested"
        print(f"agentctl: stopped by {reason}", file=sys.stderr)
        if reason == "SIGINT":
            return 130
    return 0


def _cmd_status(args) -> int:
    backend = backend_from_spec(args.backend)
    _print_json(asdict(backend.status()))
    return 0


def _cmd_policies(args) -> int:
    backend = backend_from_spec(args.backend)
    _print_json([policy.to_dict() for policy in backend.list_policies()])
    return 0


def _cmd_apply(args) -> int:
    backend = backend_from_spec(args.backend)
    try:
        params = json.loads(args.params)
    except json.JSONDecodeError as exc:
        print(f"invalid --params JSON: {exc}", file=sys.stderr)
        return 2
    if not isinstance(params, dict):
        print("--params must be a JSON object", file=sys.stderr)
        return 2
    result = backend.apply(args.policy, params)
    _print_json(asdict(result))
    return 0 if result.ok else 1


def _cmd_unload(args) -> int:
    backend = backend_from_spec(args.backend)
    backend.unload()
    _print_json(asdict(backend.status()))
    return 0


def _cmd_replay(args) -> int:
    router = router_from_profile(load_profile(args.profile))
    result = replay(args.path, router)
    _print_json(result.to_dict())
    if args.compare == "class":
        return 0 if result.classification_ok else 1
    return 0 if result.ok else 1


def _cmd_tools(args) -> int:
    registry = default_registry()
    if args.action == "list":
        specs = registry.list(args.group)
        if args.json:
            _print_json([spec.to_dict() for spec in specs])
        else:
            print(f"{'group':<9}{'name':<24}{'cost':<14}{'reversible':<15}side effects")
            for spec in specs:
                reversible = "yes" if spec.reversible else "no"
                print(
                    f"{spec.group:<9}{spec.name:<24}{spec.cost:<14}"
                    f"reversible={reversible:<4}{spec.side_effects}"
                )
        return 0
    _print_json(registry.get(args.name).to_dict())
    return 0


def _parse_inputs(items: list[str]) -> dict:
    values: dict = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"--input expects KEY=VALUE, got: {item}")
        key, value = item.split("=", 1)
        if not key:
            raise ValueError("--input key must not be empty")
        try:
            values[key] = json.loads(value)
        except json.JSONDecodeError:
            values[key] = value
    return values


def _cmd_skill(args) -> int:
    if args.action == "list":
        skills = load_skills(args.dir)
        for skill in skills:
            print(f"{skill.name:<28}{len(skill.steps):>2} steps  {skill.description}")
        if not skills:
            print(f"no skills found in {args.dir}")
        return 0

    skill = find_skill(args.name, args.dir)
    if args.action == "show":
        _print_json(skill.to_dict())
        return 0

    profile = load_profile(args.profile)
    backend = backend_from_spec(args.backend) if args.backend else backend_from_profile(profile)
    context = ToolContext(
        backend=backend,
        observer=observer_from_profile(profile),
        cgroup_actuator=resource_control_from_profile(profile),
    )
    run = run_skill(skill, default_registry(), context, _parse_inputs(args.input))
    _print_json(run.to_dict())
    return 0 if run.ok else 1


def _cmd_validate(args) -> int:
    if args.kind == "observations":
        result = validate_observations(
            args.path,
            require_cgroups=args.require_cgroups,
            cgroup_name=args.cgroup_name,
        )
    else:
        result = validate_decisions(args.path)
    if args.json:
        _print_json(result)
    else:
        errors = result["errors"]
        extra = ""
        if "cgroups_present" in result:
            extra = f" cgroups_present={result['cgroups_present']}"
            if "cgroups_matched" in result:
                extra += f" cgroups_matched={result['cgroups_matched']}"
        print(
            f"[ace] {result['kind']}: records={result['records']} "
            f"errors={len(errors)}{' (truncated)' if result['truncated'] else ''}"
            f"{extra}"
        )
        for error in errors[:20]:
            print(f"  line {error['line']}: {error['error']}", file=sys.stderr)
        if len(errors) > 20:
            print(f"  ... {len(errors) - 20} more errors", file=sys.stderr)
    return 0 if not result["errors"] else 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handlers = {
        "run": _cmd_run,
        "status": _cmd_status,
        "policies": _cmd_policies,
        "apply": _cmd_apply,
        "unload": _cmd_unload,
        "replay": _cmd_replay,
        "tools": _cmd_tools,
        "skill": _cmd_skill,
        "validate": _cmd_validate,
    }
    try:
        return handlers[args.command](args)
    except (BackendError, ToolError, SkillError, ValueError, OSError) as exc:
        print(f"agentctl: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("agentctl: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
