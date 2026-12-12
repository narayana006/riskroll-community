"""RiskRoll Community: Kubernetes Deployment health checks and manual rollback."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .inputs import InputError
from .rollback import manual_rollback
from .status import deployment_status, evaluate_gate


def emit(data):
    print(json.dumps(data, indent=2, sort_keys=True, allow_nan=False))


def envelope(result):
    return {"schema_version": 1, **result}


def parser():
    main = argparse.ArgumentParser(prog="riskroll", description=__doc__, allow_abbrev=False)
    main.add_argument("--version", action="version", version=__version__)
    commands = main.add_subparsers(dest="command", required=True)

    status = commands.add_parser(
        "status", allow_abbrev=False, help="inspect Kubernetes Deployment rollout health"
    )
    source = status.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path, help="saved kubectl get deployments -o json output")
    source.add_argument("--kubeconfig", type=Path, help="kubeconfig for a live read")
    status.add_argument(
        "--include-pods", action="store_true", help="include namespace Pod diagnostics"
    )
    status.add_argument(
        "--fail-on-unhealthy",
        action="store_true",
        help="fail if no Deployments are found or any is degraded or unknown",
    )
    status.add_argument(
        "--require-ready", action="store_true", help="require a nonempty set of ready Deployments"
    )
    status.add_argument(
        "--expect",
        action="append",
        default=[],
        metavar="NAMESPACE/NAME",
        help="require this Deployment to be present and ready (repeatable)",
    )
    status.add_argument("--context")
    status.add_argument("--namespace")

    rollback = commands.add_parser(
        "rollback",
        allow_abbrev=False,
        help="roll a Deployment back to an earlier revision (preview by default)",
    )
    rollback.add_argument("deployment", help="Deployment name")
    rollback.add_argument("--kubeconfig", type=Path, required=True)
    rollback.add_argument("--context")
    rollback.add_argument("--namespace")
    rollback.add_argument("--to-revision", type=int, help="revision number; default: previous")
    rollback.add_argument(
        "--execute", action="store_true", help="apply the rollback (otherwise preview only)"
    )
    rollback.add_argument(
        "--allow-healthy",
        action="store_true",
        help="explicitly permit an elective rollback of a reviewed ready Deployment",
    )
    rollback.add_argument(
        "--confirm",
        metavar="PREVIEW_ID",
        help="required with --execute, use the ID returned by preview",
    )
    return main


def run(args):
    if args.command == "status":
        report = deployment_status(args)
        if args.fail_on_unhealthy or args.require_ready or args.expect:
            report["gate"] = evaluate_gate(report["deployments"], args)
        emit(envelope(report))
        return 1 if "gate" in report and not report["gate"]["passed"] else 0
    result = manual_rollback(args)
    emit({"schema_version": 2, **result})
    if "error" in result:
        print("riskroll: " + result["error"], file=sys.stderr)
        return 2
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return run(args)
    except (InputError, OSError, UnicodeError) as exc:
        print(f"riskroll: {exc}", file=sys.stderr)
        return 2
