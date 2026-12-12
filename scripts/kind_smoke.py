"""Opt-in live test. Creates and deletes only its own disposable kind cluster."""

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

IMAGE = "nginx:stable-alpine"


def exercise(config, context, image, cli, namespace="default"):
    flags = ["--kubeconfig", str(config), "--context", context, "--namespace", namespace]

    def kube(*args):
        return subprocess.check_output(["kubectl", *flags, *args], text=True)

    def rollback(*args, expected=0):
        result = subprocess.run(
            [*cli, "rollback", "web", *flags, *args], capture_output=True, text=True, timeout=155
        )
        assert result.returncode == expected, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    def template():
        return json.loads(kube("get", "deployment/web", "-o", "json"))["spec"]["template"]

    def wait_ready():
        kube("rollout", "status", "deployment/web", "--timeout=90s")

    kube("create", "deployment", "web", "--image", image)
    wait_ready()
    first = template()
    kube("set", "env", "deployment/web", "EXAMPLE_VERSION=two")
    wait_ready()
    second = template()
    assert first != second
    preview = rollback()
    assert template() == second and preview["to_revision"] == 1
    assert any(field.endswith("].env") for field in preview["changed_fields"])
    assert rollback("--to-revision", "2")["rollout"] == "skipped"
    execute = ["--execute", "--confirm", preview["preview_id"]]
    restored = rollback(*execute)
    assert restored["verified_revision"] == 3 and template() == first
    assert rollback(*execute, expected=2)["write"] == "not_attempted"
    assert template() == first
    print("PASS preview, unchanged target, verified restoration, stale confirmation", flush=True)

    # Force a long enough availability wait to replace the release mid-verification.
    kube("patch", "deployment/web", "--type=merge", "-p", '{"spec":{"minReadySeconds":20}}')
    preview = rollback()
    cmd = [*cli, "rollback", "web", *flags, "--execute", "--confirm", preview["preview_id"]]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        try:
            deadline = time.monotonic() + 20
            while template() != second:
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("rollback did not apply in time")
                time.sleep(0.2)
            kube("set", "env", "deployment/web", "EXAMPLE_VERSION=competing")
            out, err = proc.communicate(timeout=30)
            assert proc.returncode == 2, (out, err)
            report = json.loads(out)
            assert report["rollout"] == "superseded" and report["changed"] is True, report
            assert template() not in (first, second)
        finally:
            if proc.poll() is None:
                proc.kill()
    print("PASS concurrent release detected without overwriting it")


def main():
    name = "riskroll-" + uuid.uuid4().hex[:10]
    image = os.environ.get("RISKROLL_TEST_IMAGE", IMAGE)
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config"
        env = {**os.environ, "KUBECONFIG": str(config)}
        try:
            subprocess.run(
                [
                    "kind",
                    "create",
                    "cluster",
                    "--name",
                    name,
                    "--kubeconfig",
                    str(config),
                    "--wait",
                    "90s",
                ],
                env=env,
                check=True,
            )
            subprocess.run(
                ["kind", "load", "docker-image", image, "--name", name], env=env, check=True
            )
            exercise(config, "kind-" + name, image, [sys.executable, "-m", "riskroll"])
        finally:
            subprocess.run(["kind", "delete", "cluster", "--name", name], env=env, check=True)


if __name__ == "__main__":
    main()
