"""RiskRoll Community: Kubernetes Deployment health checks and manual rollback."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .inputs import InputError
from .rollback import manual_rollback
from .status import deployment_status

UNHEALTHY = {"degraded", "unknown"}


def emit(data):
    print(json.dumps(data, indent=2, sort_keys=True, allow_nan=False))


def envelope(result):
    return {"schema_version": 1, **result}


def parser():
    main = argparse.ArgumentParser(prog="riskroll", description=__doc__)
    main.add_argument("--version", action="version", version=__version__)
    commands = main.add_subparsers(dest="command", required=True)

    status = commands.add_parser("status", help="inspect Kubernetes Deployment rollout health")
    source = status.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path, help="saved kubectl get deployments -o json output")
    source.add_argument("--kubeconfig", type=Path, help="kubeconfig for a live read")
    status.add_argument(
        "--include-pods", action="store_true", help="include namespace Pod diagnostics"
    )
    status.add_argument(
        "--fail-on-unhealthy",
        action="store_true",
        help="exit 1 when any Deployment is degraded or unknown (useful in CI)",
    )
    status.add_argument("--context")
    status.add_argument("--namespace")

    rollback = commands.add_parser(
        "rollback", help="roll a Deployment back to an earlier revision (preview by default)"
    )
    rollback.add_argument("deployment", help="Deployment name")
    rollback.add_argument("--kubeconfig", type=Path, required=True)
    rollback.add_argument("--context")
    rollback.add_argument("--namespace")
    rollback.add_argument("--to-revision", type=int, help="revision number; default: previous")
    rollback.add_argument(
        "--execute", action="store_true", help="apply the rollback (otherwise preview only)"
    )
    return main


def run(args):
    if args.command == "status":
        report = deployment_status(args)
        emit(envelope(report))
        if args.fail_on_unhealthy and any(
            row["state"] in UNHEALTHY for row in report["deployments"]
        ):
            return 1
        return 0
    emit(envelope(manual_rollback(args)))
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return run(args)
    except (InputError, OSError, UnicodeError) as exc:
        print(f"riskroll: {exc}", file=sys.stderr)
        return 2
