import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from riskroll.cli import main


def deployment():
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "checkout", "namespace": "shop", "generation": 2},
        "spec": {"replicas": 1},
        "status": {
            "observedGeneration": 2,
            "conditions": [
                {"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}
            ],
            "replicas": 1,
            "updatedReplicas": 1,
            "availableReplicas": 1,
            "readyReplicas": 1,
        },
    }


class DeploymentStatusTests(unittest.TestCase):
    def command(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["status", *args])
        self.assertEqual(code, expected, err.getvalue())
        if code:
            self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        return json.loads(out.getvalue())

    def snapshot(self, obj, *args, expected=0):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("subprocess.run", side_effect=AssertionError),
        ):
            path = Path(folder) / "snapshot.json"
            path.write_text(json.dumps(obj), encoding="utf-8")
            return self.command("--file", str(path), *args, expected=expected)

    def test_controller_lifecycle_and_condition_evidence(self):
        for state, spec, status, extra in [
            ("ready", {}, {}, {}),
            ("unknown", {}, {"observedGeneration": 1}, {}),
            ("progressing", {}, {"updatedReplicas": 0}, {}),
            ("paused", {"paused": True}, {}, {}),
            ("terminating", {}, {}, {"deletionTimestamp": "2026-11-01T00:00:00Z"}),
            ("unknown", {}, {"conditions": []}, {}),
            ("unknown", {}, {"conditions": [{"type": "Progressing", "status": "Unknown"}]}, {}),
            (
                "degraded",
                {},
                {
                    "conditions": [
                        {
                            "type": "Progressing",
                            "status": "False",
                            "reason": "ProgressDeadlineExceeded",
                        }
                    ]
                },
                {},
            ),
            (
                "degraded",
                {},
                {
                    "conditions": [
                        {"type": "ReplicaFailure", "status": "True", "reason": "FailedCreate"}
                    ]
                },
                {},
            ),
        ]:
            with self.subTest(state=state, status=status):
                d = deployment()
                d["spec"].update(spec)
                d["status"].update(status)
                if state == "degraded":
                    d["status"].update(availableReplicas=0, readyReplicas=0)
                    d["status"]["conditions"].append({"type": "Available", "status": "False"})
                d["metadata"].update(extra)
                row = self.snapshot(d)["deployments"][0]
                self.assertEqual(row["state"], state)
                if state == "degraded":
                    self.assertEqual(
                        row["conditions"][1]["reason"], status["conditions"][0]["reason"]
                    )

    def test_scaled_down_and_unobserved_typed_list(self):
        a = deployment()
        del a["apiVersion"], a["kind"]
        a["spec"]["replicas"] = 0
        a["status"] = {"observedGeneration": 2}
        b = deployment()
        b["metadata"]["name"] = "billing"
        del b["status"]
        rows = self.snapshot({"apiVersion": "apps/v1", "kind": "DeploymentList", "items": [a, b]})
        self.assertEqual(rows["source"]["type"], "snapshot")
        self.assertEqual(
            [(r["name"], r["state"]) for r in rows["deployments"]],
            [("billing", "unknown"), ("checkout", "scaled_down")],
        )
        self.assertIsNone(rows["deployments"][0]["observed_generation"])

    def test_rejects_malformed_snapshots(self):
        d = deployment()
        d["status"]["conditions"] *= 2
        self.assertIn("condition", self.snapshot(d, expected=2))
        d = deployment()
        d["spec"]["paused"] = "false"
        self.assertIn("boolean", self.snapshot(d, expected=2))
        self.assertIn("Deployment", self.snapshot({"apiVersion": "v1", "kind": "Pod"}, expected=2))
        self.assertIn(
            "Deployment",
            self.snapshot({"apiVersion": "v1", "kind": "List", "items": [{}]}, expected=2),
        )
        self.assertIn("live", self.snapshot(deployment(), "--namespace", "shop", expected=2))

    def test_live_permissions_scope_and_failures(self):
        args = ["--kubeconfig", "config", "--context", "test", "--namespace", "shop"]
        listing = {"apiVersion": "v1", "kind": "List", "items": []}
        with patch("subprocess.run") as run:
            self.command("--kubeconfig", "config", expected=2)
            run.assert_not_called()
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps(listing), "")
            self.assertEqual(self.command(*args)["deployments"], [])
            self.assertEqual(
                run.call_args.args[0],
                [
                    "kubectl",
                    "--kubeconfig",
                    "config",
                    "--context",
                    "test",
                    "--namespace",
                    "shop",
                    "--request-timeout=15s",
                    "get",
                    "deployments.apps",
                    "-o",
                    "json",
                ],
            )
            listing["items"] = [deployment()]
            run.return_value.stdout = json.dumps(listing)
            self.assertEqual(self.command(*args)["deployments"][0]["state"], "ready")
            listing["items"][0]["metadata"]["namespace"] = "other"
            run.return_value.stdout = json.dumps(listing)
            self.assertIn("outside", self.command(*args, expected=2))
            run.return_value = subprocess.CompletedProcess([], 1, "", "Forbidden")
            self.assertIn("Forbidden", self.command(*args, expected=2))

    def test_optional_pod_diagnostics_and_namespace_boundary(self):
        pod = {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": "pod-1", "namespace": "shop"},
            "status": {
                "phase": "Pending",
                "conditions": [
                    {"type": "PodScheduled", "status": "False", "reason": "Unschedulable"}
                ],
                "initContainerStatuses": [
                    {
                        "name": "init",
                        "state": {"terminated": {"reason": "Completed", "exitCode": 0}},
                    }
                ],
                "containerStatuses": [
                    {
                        "name": "worker",
                        "ready": False,
                        "restartCount": 3,
                        "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                    },
                    {"name": "proxy", "state": {"waiting": {"reason": "ImagePullBackOff"}}},
                ],
            },
        }
        listing = {"apiVersion": "v1", "kind": "List", "items": [pod, deployment()]}
        self.assertIn("combined", self.snapshot(deployment(), "--include-pods", expected=2))
        report = self.snapshot(listing, "--include-pods")
        self.assertEqual(report["deployments"][0]["state"], "ready")
        row = report["pods"][0]
        self.assertEqual(row["conditions"][0]["reason"], "Unschedulable")
        self.assertEqual(
            [(c["group"], c["reason"]) for c in row["containers"]],
            [("init", "Completed"), ("app", "CrashLoopBackOff"), ("app", "ImagePullBackOff")],
        )
        self.assertEqual(row["containers"][1]["restarts"], 3)
        self.assertIn("Deployment", self.snapshot(listing, expected=2))
        args = [
            "--kubeconfig",
            "config",
            "--context",
            "test",
            "--namespace",
            "shop",
            "--include-pods",
        ]
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps(listing), "")
            self.assertEqual(self.command(*args)["pods"], report["pods"])
            self.assertIn("deployments.apps,pods", run.call_args.args[0])
            pod["metadata"]["namespace"] = "other"
            run.return_value.stdout = json.dumps(listing)
            self.assertIn("outside", self.command(*args, expected=2))
        pod["status"]["containerStatuses"][0]["state"]["running"] = {}
        self.assertIn("multiple", self.snapshot(listing, "--include-pods", expected=2))
        pod["apiVersion"] = "invalid"
        self.assertIn("v1 Pod", self.snapshot(listing, "--include-pods", expected=2))

    def test_snapshot_encodings_and_byte_digest(self):
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.json"
            for encoding in ("utf-8", "utf-8-sig", "utf-16"):
                data = json.dumps(deployment()).encode(encoding)
                path.write_bytes(data)
                report = self.command("--file", str(path))
                self.assertEqual(report["source"]["sha256"], hashlib.sha256(data).hexdigest())
                self.assertEqual(report["deployments"][0]["state"], "ready")

    def test_repeated_single_value_options_rejected_before_io(self):
        for flag, value in [
            ("--file", "snapshot.json"),
            ("--context", "dev"),
            ("--namespace", "shop"),
            ("--kubeconfig", "config"),
            ("--to-revision", "2"),
            ("--confirm", "id"),
        ]:
            cmd = ["status"] if flag == "--file" else ["rollback", "web"]
            if flag not in {"--file", "--kubeconfig"}:
                cmd += ["--kubeconfig", "config"]
            error = io.StringIO()
            with (
                patch("subprocess.run", side_effect=AssertionError),
                contextlib.redirect_stderr(error),
                self.assertRaises(SystemExit) as exc,
            ):
                main([*cmd, flag, value, f"{flag}={value}"])
            self.assertEqual(exc.exception.code, 2)
            self.assertIn("only be supplied once", error.getvalue())

    def test_previous_exit_separate_from_present_wait(self):
        pod = {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"namespace": "shop", "name": "demo"},
            "status": {
                "containerStatuses": [
                    {
                        "name": "web",
                        "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                        "lastState": {
                            "terminated": {
                                "reason": "OOMKilled",
                                "exitCode": 137,
                                "message": "not for report",
                            }
                        },
                    }
                ]
            },
        }
        combined = {"apiVersion": "v1", "kind": "List", "items": [deployment(), pod]}
        self.assertIn("--include-pods", self.snapshot(combined, expected=2))
        result = self.snapshot(combined, "--include-pods")
        app = result["pods"][0]["containers"][0]
        self.assertEqual(app["reason"], "CrashLoopBackOff")
        self.assertEqual(app["previous_termination"], {"reason": "OOMKilled", "exit_code": 137})
        self.assertEqual(result["deployments"][0]["state"], "ready")
