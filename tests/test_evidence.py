import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_gate import ready

from riskroll.cli import main
from riskroll.inputs import InputError, decode
from riskroll.kube import Kubernetes
from riskroll.status import deployment_row
from scripts.kind_smoke import exercise


class EvidenceTests(unittest.TestCase):
    def test_paginated_input_never_establishes_readiness(self):
        bad = ready("unhealthy")
        bad["status"]["observedGeneration"] = 0
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.json"
            for kind, version in [("DeploymentList", "apps/v1"), ("List", "v1")]:
                for meta, items, code in [
                    ({"continue": "page2"}, [ready()], 2),
                    ({"remainingItemCount": 1}, [ready()], 2),
                    ({"continue": ""}, [ready(), bad], 1),
                    ({"continue": "", "remainingItemCount": 0}, [ready()], 0),
                ]:
                    path.write_text(
                        json.dumps(
                            {"kind": kind, "apiVersion": version, "metadata": meta, "items": items}
                        ),
                        encoding="utf8",
                    )
                    for flag in ("--require-ready", "--fail-on-unhealthy"):
                        with (
                            contextlib.redirect_stdout(io.StringIO()),
                            contextlib.redirect_stderr(io.StringIO()),
                        ):
                            self.assertEqual(main(["status", "--file", str(path), flag]), code)

    def test_reject_duplicate_keys_at_every_depth(self):
        for values in [(0, 1), (1, 0), (1, 1)]:
            a, b = values
            obj = f'{{"availableReplicas":{a},"availableReplicas":{b}}}'
            for data in (obj, '{"items":[{"status":' + obj + "}]}"):
                with self.assertRaisesRegex(InputError, "duplicate"):
                    decode(data, "snapshot")

    def test_replica_inconsistencies_and_valid_surge(self):
        for changes in [
            {"readyReplicas": 0},
            {"unavailableReplicas": 1},
            {"replicas": 0},
            {"updatedReplicas": 2},
            {"availableReplicas": 2},
        ]:
            obj = ready()
            obj["status"].update(changes)
            self.assertEqual(deployment_row(obj, False)["state"], "unknown")
        surge = ready()
        surge["status"].update(replicas=2, unavailableReplicas=1)
        self.assertEqual(deployment_row(surge, False)["state"], "progressing")

    def test_utf8_output_ignores_system_encoding(self):
        api = Kubernetes("unused", "test", "shop")
        api.prefix = [sys.executable, "-c", r"import sys;sys.stdout.buffer.write(b'caf\xc3\xa9')"]
        with patch("subprocess._text_encoding", return_value="cp1252", create=True):
            self.assertEqual(api.command("fixture"), "café")

    def test_smoke_rejects_unchanged_templates_even_in_optimized_mode(self):
        output = io.StringIO()
        with (
            patch(
                "subprocess.check_output",
                return_value='{"metadata":{"resourceVersion":"1"},"status":{},"spec":{"template":{}}}',
            ),
            patch("scripts.kind_smoke.time.sleep"),
            patch("subprocess.run", side_effect=AssertionError),
            contextlib.redirect_stdout(output),
            self.assertRaisesRegex(RuntimeError, "identical"),
        ):
            exercise("unused", "fixture", "image", ["unused"])
        self.assertNotIn("PASS", output.getvalue())
