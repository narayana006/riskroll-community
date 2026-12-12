import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from riskroll.cli import main

BASE = ["--kubeconfig", "config", "--context", "test", "--namespace", "shop"]
PREFIX = [
    "kubectl",
    "--kubeconfig",
    "config",
    "--context",
    "test",
    "--namespace",
    "shop",
    "--request-timeout=15s",
]
HISTORY = "deployment.apps/web\nREVISION  CHANGE-CAUSE\n1         <none>\n2         <none>\n"


def ok(stdout=""):
    return subprocess.CompletedProcess([], 0, stdout, "")


class RollbackTests(unittest.TestCase):
    def command(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(args))
        self.assertEqual(code, expected, err.getvalue())
        return json.loads(out.getvalue()) if code == 0 else err.getvalue()

    def test_preview_is_default_and_uses_server_dry_run(self):
        with patch("subprocess.run", side_effect=[ok(HISTORY), ok("{}")]) as run:
            result = self.command("rollback", "web", *BASE)
        self.assertEqual(result["mode"], "preview")
        self.assertFalse(result["changed"])
        self.assertEqual(result["to_revision"], "previous")
        calls = [c.args[0] for c in run.call_args_list]
        self.assertEqual(calls[0], [*PREFIX, "rollout", "history", "deployment/web"])
        self.assertEqual(
            calls[1],
            [*PREFIX, "rollout", "undo", "deployment/web", "--dry-run=server", "-o", "json"],
        )

    def test_execute_applies_and_waits_for_rollout(self):
        responses = [ok(HISTORY), ok("deployment.apps/web rolled back"), ok("done")]
        with patch("subprocess.run", side_effect=responses) as run:
            result = self.command("rollback", "web", *BASE, "--to-revision", "1", "--execute")
        self.assertEqual(result["mode"], "execute")
        self.assertTrue(result["changed"])
        self.assertEqual(result["to_revision"], 1)
        calls = [c.args[0] for c in run.call_args_list]
        self.assertEqual(
            calls[1], [*PREFIX, "rollout", "undo", "deployment/web", "--to-revision=1"]
        )
        self.assertEqual(
            calls[2][len(PREFIX) : len(PREFIX) + 3], ["rollout", "status", "deployment/web"]
        )

    def test_rejects_bad_input_without_calling_kubectl(self):
        with patch("subprocess.run", side_effect=AssertionError):
            self.assertIn(
                "requires", self.command("rollback", "web", "--kubeconfig", "c", expected=2)
            )
            self.assertIn("invalid", self.command("rollback", "Bad_Name", *BASE, expected=2))
            self.assertIn(
                "to-revision",
                self.command("rollback", "web", *BASE, "--to-revision", "0", expected=2),
            )

    def test_kubectl_failure_is_reported(self):
        failure = subprocess.CompletedProcess([], 1, "", "Forbidden")
        with patch("subprocess.run", return_value=failure):
            self.assertIn("Forbidden", self.command("rollback", "web", *BASE, expected=2))


class FailOnUnhealthyTests(unittest.TestCase):
    def test_exit_code_reflects_health(self):
        healthy = {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "web", "namespace": "shop", "generation": 1},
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
        broken = json.loads(json.dumps(healthy))
        broken["status"]["conditions"].append(
            {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded"}
        )
        for obj, code in ((healthy, 0), (broken, 1)):
            with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
                path = Path(folder) / "d.json"
                path.write_text(json.dumps(obj), encoding="utf-8")
                self.assertEqual(main(["status", "--file", str(path), "--fail-on-unhealthy"]), code)
                self.assertEqual(main(["status", "--file", str(path)]), 0)


if __name__ == "__main__":
    unittest.main()
