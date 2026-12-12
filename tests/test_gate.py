import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from riskroll.cli import main


def ready(name="web"):
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": "shop", "generation": 1},
        "spec": {"replicas": 1},
        "status": {
            "observedGeneration": 1,
            "replicas": 1,
            "updatedReplicas": 1,
            "readyReplicas": 1,
            "availableReplicas": 1,
            "conditions": [{"type": "Available", "status": "True"}],
        },
    }


class GateTests(unittest.TestCase):
    def report(self, items, *args, expected):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "data.json"
            path.write_text(
                json.dumps({"kind": "List", "apiVersion": "v1", "items": items}), encoding="utf8"
            )
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(["status", "--file", str(path), "--include-pods", *args])
        self.assertEqual(code, expected, err.getvalue())
        if expected == 2:
            self.assertTrue(err.getvalue())
            return
        report = json.loads(out.getvalue())
        if args:
            self.assertEqual(report["gate"]["passed"], code == 0)
        return report

    def test_no_deployments_fails_gate_only(self):
        pod = {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": "worker", "namespace": "shop"},
        }
        for items in ([], [pod]):
            self.assertNotIn("gate", self.report(items, expected=0))
            for flag in ("--fail-on-unhealthy", "--require-ready"):
                result = self.report(items, flag, expected=1)
                self.assertEqual(result["gate"]["failures"], [{"state": "no_deployments"}])

    def test_degraded_or_unknown(self):
        d = ready()
        self.report([d], "--fail-on-unhealthy", expected=0)
        d["status"]["conditions"].append(
            {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded"}
        )
        self.report([d], expected=0)
        self.report([d], "--fail-on-unhealthy", expected=1)
        d["status"] = {"observedGeneration": 1}
        result = self.report([d], "--fail-on-unhealthy", expected=1)
        self.assertEqual(result["deployments"][0]["state"], "unknown")

    def test_strict_gate_requires_ready(self):
        self.report([ready()], "--require-ready", expected=0)
        for state in ("progressing", "scaled_down", "terminating", "paused", "unknown"):
            d = ready()
            if state == "progressing":
                d["status"]["availableReplicas"] = 0
                self.report([d], "--fail-on-unhealthy", expected=0)
            elif state == "scaled_down":
                d["spec"]["replicas"] = 0
                d["status"] = {"observedGeneration": 1}
            elif state == "terminating":
                d["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
            elif state == "paused":
                d["spec"]["paused"] = True
            else:
                d["metadata"]["generation"] = 2
            result = self.report([d], "--require-ready", expected=1)
            self.assertEqual(result["gate"]["failures"][0]["state"], state)

    def test_expect_is_scoped_and_composable(self):
        other = ready("other")
        other["spec"]["paused"] = True
        rows = [ready(), other]
        self.report(rows, "--expect", "shop/web", expected=0)
        self.report(rows, "--expect", "shop/web", "--require-ready", expected=1)
        self.report(rows, "--expect", "shop/web", "--expect", "shop/other", expected=1)
        report = self.report(rows, "--expect", "staging/web", expected=1)
        self.assertEqual(
            report["gate"]["failures"], [{"deployment": "staging/web", "state": "missing"}]
        )
        self.report(rows, "--expect", "web", expected=2)
        self.report([ready(), ready()], "--require-ready", expected=2)

    def test_completed_rollout_loses_minimum_availability(self):
        obj = ready()
        obj["status"].update(
            readyReplicas=0,
            availableReplicas=0,
            unavailableReplicas=1,
            conditions=[
                {"type": "Available", "status": "False", "reason": "MinimumReplicasUnavailable"},
                {"type": "Progressing", "status": "True", "reason": "NewReplicaSetAvailable"},
            ],
        )
        for flags in (["--fail-on-unhealthy"], ["--require-ready"], ["--expect", "shop/web"]):
            report = self.report([obj], *flags, expected=1)
            self.assertEqual(report["deployments"][0]["state"], "degraded")
        obj["status"]["conditions"][1]["reason"] = "ReplicaSetUpdated"
        report = self.report([obj], "--fail-on-unhealthy", expected=0)
        self.assertEqual(report["deployments"][0]["state"], "progressing")

    def test_pause_preserves_failure_and_unknown_conditions(self):
        for paused, value, reason, state in [
            (True, "Unknown", "DeploymentPaused", "paused"),
            (True, "False", "ProgressDeadlineExceeded", "degraded"),
            (True, "Unknown", "Other", "unknown"),
            (False, "Unknown", "DeploymentPaused", "unknown"),
        ]:
            obj = ready()
            obj["spec"]["paused"] = paused
            obj["status"]["conditions"].append(
                {"type": "Progressing", "status": value, "reason": reason}
            )
            report = self.report([obj], "--fail-on-unhealthy", expected=int(state != "paused"))
            self.assertEqual(report["deployments"][0]["state"], state)
            self.report([obj], "--require-ready", expected=1)
