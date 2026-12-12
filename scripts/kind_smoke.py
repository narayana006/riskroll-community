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


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def exercise(config, context, image, cli, namespace="default"):
    flags = ["--kubeconfig", str(config), "--context", context, "--namespace", namespace]

    def kube(*args):
        return subprocess.check_output(["kubectl", *flags, *args], encoding="utf-8", timeout=105)

    def rollback(*args, expected=0):
        result = subprocess.run(
            [*cli, "rollback", "web", *flags, *args],
            capture_output=True,
            encoding="utf-8",
            timeout=155,
        )
        check(result.returncode == expected, (result.stdout, result.stderr))
        return json.loads(result.stdout)

    def template():
        return json.loads(kube("get", "deployment/web", "-o", "json"))["spec"]["template"]

    def wait_ready():
        kube("rollout", "status", "deployment/web", "--timeout=90s")
        # Rollout status can finish while the controller is still updating
        # resourceVersion as previous Pods terminate. Start from a quiet baseline.
        deadline = time.monotonic() + 30
        version = None
        while time.monotonic() < deadline:
            obj = json.loads(kube("get", "deployment/web", "-o", "json"))
            current = obj["metadata"]["resourceVersion"]
            if current == version and not obj["status"].get("terminatingReplicas"):
                return
            version = current
            time.sleep(1)
        raise RuntimeError("test Deployment did not settle before preview")

    kube("create", "deployment", "web", "--image", image)
    wait_ready()
    first = template()
    kube("set", "env", "deployment/web", "EXAMPLE_VERSION=two")
    wait_ready()
    second = template()
    check(first != second, "test revisions are identical")
    preview = rollback()
    check(template() == second and preview["to_revision"] == 1, "incorrect or mutating preview")
    check(any(field.endswith("].env") for field in preview["changed_fields"]), "missing env change")
    same = rollback("--to-revision", "2")
    check(same["rollout"] == "skipped" and same["changed"] is False, "incorrect no-op")
    execute = ["--execute", "--confirm", preview["preview_id"]]
    refused = rollback(*execute, expected=2)
    check(refused["write"] == "not_attempted" and "--allow-healthy" in refused["error"], refused)
    restored = rollback(*execute, "--allow-healthy")
    check(restored["verified_revision"] == 3 and template() == first, restored)
    replay = rollback(*execute, "--allow-healthy", expected=2)
    check(replay["write"] == "not_attempted" and template() == first, replay)
    print(
        "PASS preview, unchanged target, healthy guard, restoration, stale confirmation", flush=True
    )

    # Force a long enough availability wait to change the workload during verification.
    kube("patch", "deployment/web", "--type=merge", "-p", '{"spec":{"minReadySeconds":15}}')
    wait_ready()

    def during_verification(target, action, expected, follow_up=None):
        preview = rollback()
        cmd = [
            *cli,
            "rollback",
            "web",
            *flags,
            "--execute",
            "--confirm",
            preview["preview_id"],
            "--allow-healthy",
        ]
        with subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8"
        ) as proc:
            try:
                deadline = time.monotonic() + 25
                while template() != target:
                    if proc.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError("rollback did not apply in time")
                    time.sleep(0.2)
                kube(*action)
                if follow_up:
                    # Give the CLI time to observe the intermediate target.
                    time.sleep(3)
                    kube(*follow_up)
                out, err = proc.communicate(timeout=65)
                check(proc.returncode == expected, (out, err))
                return json.loads(out)
            finally:
                if proc.poll() is None:
                    proc.kill()

    scaled = during_verification(second, ["scale", "deployment/web", "--replicas=2"], 0)
    check(
        scaled["rollout"] == "complete" and scaled["scaled"] and scaled["desired_replicas"] == 2,
        scaled,
    )
    check(template() == second, "scaling changed the restored template")
    print("PASS verified two replicas after concurrent scaling", flush=True)

    returned = during_verification(
        first,
        ["scale", "deployment/web", "--replicas=1"],
        0,
        follow_up=["scale", "deployment/web", "--replicas=2"],
    )
    check(returned["replica_goals"] == [2, 1, 2] and returned["desired_replicas"] == 2, returned)
    print("PASS verified a return to the original scale", flush=True)

    drift = during_verification(
        second, ["annotate", "deployment/web", "example.org/review=changed"], 2
    )
    check(drift["rollout"] == "drift" and drift["changed"] is True, drift)
    print("PASS detected annotation drift during verification", flush=True)
    wait_ready()

    report = during_verification(
        first, ["set", "env", "deployment/web", "EXAMPLE_VERSION=competing"], 2
    )
    check(report["rollout"] == "superseded" and report["changed"] is True, report)
    check(template() not in (first, second), "competing deployment was overwritten")
    print("PASS concurrent release detected without overwriting it")


def main():
    name = "riskroll-" + uuid.uuid4().hex[:10]
    image = os.environ.get("RISKROLL_TEST_IMAGE", IMAGE)
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config"
        env = {**os.environ, "KUBECONFIG": str(config)}
        try:
            command = [
                "kind",
                "create",
                "cluster",
                "--name",
                name,
                "--kubeconfig",
                str(config),
                "--wait",
                "90s",
            ]
            if os.environ.get("RISKROLL_KIND_IMAGE"):
                command.extend(["--image", os.environ["RISKROLL_KIND_IMAGE"]])
            subprocess.run(command, env=env, check=True)
            subprocess.run(
                ["kind", "load", "docker-image", image, "--name", name], env=env, check=True
            )
            exercise(config, "kind-" + name, image, [sys.executable, "-m", "riskroll"])
        finally:
            subprocess.run(["kind", "delete", "cluster", "--name", name], env=env, check=True)


if __name__ == "__main__":
    main()
