"""A kubectl wrapper pinned to one kubeconfig, context and namespace."""

import re
import subprocess

from .inputs import InputError, word


def resource_name(value, field):
    value = word(value, field)
    if len(value) > 253 or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", value):
        raise InputError(f"invalid Kubernetes {field}")
    return value


class Kubernetes:
    def __init__(self, config, context, namespace):
        self.prefix = [
            "kubectl",
            "--kubeconfig",
            str(config),
            "--context",
            word(context, "context"),
            "--namespace",
            resource_name(namespace, "namespace"),
            "--request-timeout=15s",
        ]
        self.namespace = namespace
        self.context = context

    def command(self, *args, timeout=135):
        try:
            result = subprocess.run(
                [*self.prefix, *args],
                capture_output=True,
                encoding="utf-8",
                errors="strict",
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise InputError(f"Kubernetes request could not complete: {exc}") from exc
        if result.returncode:
            raise InputError(f"Kubernetes rejected {args[0]}: {result.stderr.strip()[:600]}")
        return result.stdout
