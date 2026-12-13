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


class SingleValue(argparse.Action):
    """Never silently replace a source, target or approval from a wrapper script."""

    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            raise argparse.ArgumentError(self, "may only be supplied once")
        setattr(namespace, self.dest, values)


def parser():
    main = argparse.ArgumentParser(prog="riskroll", description=__doc__, allow_abbrev=False)
    main.add_argument("--version", action="version", version=__version__)
    commands = main.add_subparsers(dest="command", required=True)

    status = commands.add_parser(
        "status", allow_abbrev=False, help="inspect Kubernetes Deployment rollout health"
    )
    source = status.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--file",
        action=SingleValue,
        type=Path,
        help="saved kubectl JSON, UTF-8 or UTF-16 with BOM. For combined lists add --include-pods",
    )
    source.add_argument(
        "--kubeconfig", action=SingleValue, type=Path, help="kubeconfig for a live read"
    )
    status.add_argument(
        "--include-pods", action="store_true", help="include namespace Pod diagnostics"
    )
    status.add_argument(
        "--fail-on-unhealthy",
        action="store_true",
        help="fail on empty, degraded, unknown or zero available replicas with a positive goal",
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
    status.add_argument("--context", action=SingleValue, help="required with --kubeconfig")
    status.add_argument("--namespace", action=SingleValue, help="required with --kubeconfig")

    rollback = commands.add_parser(
        "rollback",
        allow_abbrev=False,
        help="roll a Deployment back to an earlier revision (preview by default)",
    )
    rollback.add_argument("deployment", help="Deployment name")
    rollback.add_argument("--kubeconfig", action=SingleValue, type=Path, required=True)
    rollback.add_argument("--context", action=SingleValue, help="required with --kubeconfig")
    rollback.add_argument("--namespace", action=SingleValue, help="required with --kubeconfig")
    rollback.add_argument(
        "--to-revision", action=SingleValue, type=int, help="revision number; default: previous"
    )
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
        action=SingleValue,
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
