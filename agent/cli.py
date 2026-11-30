# SPDX-License-Identifier: Apache-2.0
"""agentctl — CLI for running and inspecting the adaptive scheduling agent."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from .backend import BackendError, backend_from_spec
from .decisions import DecisionLog, replay
from .loop import AgentLoop
from .profile import (
    backend_from_profile,
    decisions_path,
    interval_ms,
    load_profile,
    observer_from_profile,
    router_from_profile,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentctl", description="ACE scheduling agent")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the observe/route/apply loop")
    run.add_argument("--profile", required=True)
    run.add_argument("--steps", type=int, help="stop after N observation windows")
    run.add_argument("--interval", type=float, help="seconds between windows (default from profile)")
    run.add_argument("--log", help="override decisions.jsonl path")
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

    return parser


def _print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _cmd_run(args) -> int:
    profile = load_profile(args.profile)
    backend = backend_from_spec(args.backend) if args.backend else backend_from_profile(profile)
    loop = AgentLoop(
        backend=backend,
        observer=observer_from_profile(profile),
        router=router_from_profile(profile),
        log=DecisionLog(decisions_path(profile, args.log)),
        interval_ms=interval_ms(profile),
        echo=not args.quiet,
    )
    stats = loop.run(steps=args.steps, interval_s=args.interval)
    print(
        f"[ace] windows={stats.windows} decisions={stats.decisions} "
        f"applied={stats.applied} failed={stats.failed} degraded={stats.degraded}"
    )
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
    _print_json(
        {
            "total": result.total,
            "matched": result.matched,
            "mismatches": result.mismatches,
        }
    )
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handlers = {
        "run": _cmd_run,
        "status": _cmd_status,
        "policies": _cmd_policies,
        "apply": _cmd_apply,
        "unload": _cmd_unload,
        "replay": _cmd_replay,
    }
    try:
        return handlers[args.command](args)
    except (BackendError, ValueError, FileNotFoundError) as exc:
        print(f"agentctl: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
