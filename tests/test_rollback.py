import contextlib
import io
import json
import subprocess
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from riskroll.cli import main
from riskroll.history import REVISION

BASE = ["rollback", "web", "--kubeconfig", "config", "--context", "test", "--namespace", "shop"]


def template(version):
    return {
        "metadata": {"labels": {"app": "web"}},
        "spec": {
            "containers": [
                {
                    "name": "app",
                    "image": f"web:{version}",
                    "env": [{"name": "EXAMPLE", "value": f"private-value-{version}"}],
                }
            ]
        },
    }


def deployment(version=2, number=2, generation=2):
    return {
        "kind": "Deployment",
        "apiVersion": "apps/v1",
        "metadata": {
            "namespace": "shop",
            "name": "web",
            "uid": "web-id",
            "annotations": {REVISION: str(number)},
            "resourceVersion": str(100 + generation),
            "generation": generation,
        },
        "spec": {"replicas": 1, "template": template(version)},
        "status": {
            "observedGeneration": generation,
            "replicas": 1,
            "readyReplicas": 1,
            "availableReplicas": 1,
            "updatedReplicas": 1,
            "conditions": [{"type": "Available", "status": "True"}],
        },
    }


def replicas():
    items = []
    for n in (2, 1):
        obj = deployment(n, n)
        obj["kind"] = "ReplicaSet"
        obj["metadata"].update(
            name=f"web-{n}",
            uid=f"rs-{n}",
            ownerReferences=[
                {"kind": "Deployment", "uid": "web-id", "name": "web", "controller": True}
            ],
        )
        obj["spec"]["template"]["metadata"]["labels"]["pod-template-hash"] = str(n)
        items.append(obj)
    return {"kind": "List", "apiVersion": "v1", "items": items}


def replacement():
    return deployment(1, 2, 3)


class RollbackTests(unittest.TestCase):
    def invoke(self, responses, *options, expected=0, base=BASE):
        replies = iter(responses)
        self.calls = []
        self.patches = []
        self.timeouts = []

        def fake(cmd, **kwargs):
            self.assertEqual(
                cmd[:8],
                [
                    "kubectl",
                    "--kubeconfig",
                    "config",
                    "--context",
                    "test",
                    "--namespace",
                    "shop",
                    "--request-timeout=15s",
                ],
            )
            self.timeouts.append(kwargs["timeout"])
            self.calls.append(cmd[8:])
            if cmd[8] == "patch":
                path = Path(cmd[cmd.index("--patch-file") + 1])
                self.patches.append(json.loads(path.read_text(encoding="utf8")))
                self.assertNotIn("private-value", str(cmd))
            reply = next(replies)
            if isinstance(reply, BaseException):
                raise reply
            if isinstance(reply, str):
                return subprocess.CompletedProcess(cmd, 1, "", reply)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(reply), "")

        out, err = io.StringIO(), io.StringIO()
        with (
            patch("subprocess.run", side_effect=fake),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                code = main([*base, *options])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expected, (out.getvalue(), err.getvalue()))
        self.assertNotIn("private-value", out.getvalue() + err.getvalue())
        if not out.getvalue():
            self.assertIn("unrecognized arguments", err.getvalue())
            return None
        result = json.loads(out.getvalue())
        self.assertEqual(result["schema_version"], 2)
        return result

    def execution(self):
        result = self.invoke([deployment(), replicas(), replacement()])
        return ["--execute", "--confirm", result["preview_id"], "--allow-healthy"]

    def test_rejects_partial_and_unconfirmed_execution(self):
        for flag in ("--execute", "--confirm"):
            for size in range(3, len(flag)):
                with self.subTest(flag=flag[:size]):
                    self.invoke([], flag[:size], expected=2)
                    self.assertEqual(self.calls, [])
        for args in (["--execute"], ["--confirm", "id"], ["--to-revision", "0"]):
            self.assertEqual(self.invoke([], *args, expected=2)["write"], "not_attempted")
            self.assertFalse(self.calls)
        self.assertIn("requires", self.invoke([], expected=2, base=BASE[:-2])["error"])
        self.assertIn(
            "invalid",
            self.invoke([], expected=2, base=["rollback", "Bad_Name", *BASE[2:]])["error"],
        )

    def test_preview_by_default_and_explicit_revision(self):
        result = self.invoke([deployment(), replicas(), replacement()], "--to-revision", "1")
        self.assertEqual(result["to_revision"], 1)
        self.assertEqual(result["current"]["images"], {"app": "web:2"})
        self.assertEqual(result["target"]["images"], {"app": "web:1"})
        self.assertIn("spec.containers[app].env", result["changed_fields"])
        self.assertEqual(result["phase"], "previewed")
        self.assertFalse(result["changed"])
        self.assertEqual(len(self.patches), 1)
        self.assertIn("--dry-run=server", self.calls[-1])
        self.assertEqual(
            self.patches[0][-1], {"op": "replace", "path": "/spec/template", "value": template(1)}
        )

    def test_conditional_write_and_controller_revision(self):
        flags = self.execution()
        fresh = deployment()
        fresh["metadata"]["resourceVersion"] = "456"
        with patch("riskroll.rollback.time.sleep"):
            result = self.invoke(
                [
                    fresh,
                    replicas(),
                    replacement(),
                    replacement(),
                    replacement(),
                    deployment(1, 3, 4),
                ],
                *flags,
            )
        self.assertEqual(result["verified_revision"], 3)
        self.assertEqual(result["write"], "acknowledged")
        self.assertTrue(result["changed"])
        self.assertEqual(len(self.patches), 2)
        self.assertEqual(self.patches[0], self.patches[1])
        self.assertNotIn("--dry-run=server", self.calls[3])
        self.assertEqual(
            self.patches[1][:-1],
            [
                {"op": "test", "path": "/metadata/uid", "value": "web-id"},
                {"op": "test", "path": "/metadata/generation", "value": 2},
                {"op": "test", "path": "/metadata/resourceVersion", "value": "456"},
            ],
        )

    def test_noop_has_no_write(self):
        result = self.invoke([deployment(), replicas()], "--to-revision", "2")
        self.assertEqual(result["rollout"], "skipped")
        self.assertFalse(result["changed"])
        self.assertFalse(self.patches)

    def test_stale_source_or_target_rejected(self):
        flags = self.execution()
        changed = replicas()
        changed["items"][1]["spec"]["template"] = template(7)
        for src, history in [(deployment(generation=5), replicas()), (deployment(), changed)]:
            result = self.invoke([src, history], *flags, expected=2)
            self.assertIn("stale", result["error"])
            self.assertFalse(self.patches)

    def test_foreign_missing_duplicate_and_inconsistent_history(self):
        foreign = replicas()
        foreign["items"][1]["metadata"]["ownerReferences"][0]["uid"] = "other"
        duplicate = replicas()
        duplicate["items"].append(deepcopy(duplicate["items"][0]))
        for listing in (foreign, duplicate, {}, {"kind": "List", "apiVersion": "v1", "items": []}):
            result = self.invoke([deployment(), listing], expected=2)
            self.assertFalse(self.patches)
            self.assertEqual(result["write"], "not_attempted")
        self.invoke([deployment(8), replicas()], expected=2)

    def test_bad_or_mutated_dry_run_blocks_apply(self):
        flags = self.execution()
        wrong = replacement()
        wrong["metadata"]["uid"] = "other"
        for reply in ({}, wrong, deployment(7, 2, 3), "denied"):
            report = self.invoke([deployment(), replicas(), reply], *flags, expected=2)
            self.assertEqual(report["write"], "not_attempted")
            self.assertEqual(len(self.patches), 1)

    def test_failure_before_during_and_after_write(self):
        flags = self.execution()
        response = [deployment(), replicas(), replacement()]
        pre = self.invoke(["Forbidden"], *flags, expected=2)
        self.assertIn("Forbidden", pre["error"])
        self.assertEqual(pre["write"], "not_attempted")
        for failure in (subprocess.TimeoutExpired("kubectl", 135), "conflict", KeyboardInterrupt()):
            mid = self.invoke([*response, failure], *flags, expected=2)
            self.assertIsNone(mid["changed"])
            self.assertEqual(mid["write"], "unknown")
            self.assertEqual(len(self.patches), 2)
        post = self.invoke([*response, replacement(), "timeout"], *flags, expected=2)
        self.assertEqual(post["write"], "acknowledged")
        self.assertTrue(post["changed"])
        self.assertEqual(post["rollout"], "unverified")
        self.assertIn("inspect", post["next_step"])

    def test_superseded_even_if_new_rollout_is_ready(self):
        flags = self.execution()
        for newer in [deployment(3, 3, 4), deployment(1, 4, 4)]:
            result = self.invoke(
                [deployment(), replicas(), replacement(), replacement(), newer], *flags, expected=2
            )
            self.assertEqual(result["rollout"], "superseded")
            self.assertNotIn("verified_revision", result)
            self.assertEqual(len(self.patches), 2)

    def test_stale_status_cannot_verify(self):
        flags = self.execution()
        stale = deployment(1, 3, 4)
        stale["status"]["observedGeneration"] = 2
        with patch("riskroll.rollback.time.monotonic", side_effect=[0, 1, 2, 121]):
            report = self.invoke(
                [deployment(), replicas(), replacement(), replacement(), stale], *flags, expected=2
            )
        self.assertIn("timed out", report["error"])
        self.assertEqual(report["rollout"], "unverified")
        self.assertTrue(report["changed"])

    def test_confirmation_expires_on_recovery_or_missing_evidence(self):
        failed = deployment()
        failed["status"].update(
            readyReplicas=0,
            availableReplicas=0,
            conditions=[
                {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded"},
                {"type": "Available", "status": "False"},
            ],
        )
        preview = self.invoke([failed, replicas(), replacement()])
        self.assertEqual(preview["source_health"]["state"], "degraded")
        execute = ["--execute", "--confirm", preview["preview_id"]]
        for status in (
            deployment()["status"],
            {},
            {"observedGeneration": 1},
            {**deployment()["status"], "unavailableReplicas": 1},
        ):
            current = deployment()
            current["status"] = status
            current["metadata"]["resourceVersion"] = "777"
            result = self.invoke([current, replicas()], *execute, "--allow-healthy", expected=2)
            self.assertEqual(result["write"], "not_attempted")
            self.assertFalse(self.patches)
        failed["metadata"]["resourceVersion"] = "888"
        report = self.invoke(
            [failed, replicas(), replacement(), replacement(), deployment(1, 3, 4)], *execute
        )
        self.assertEqual(report["rollout"], "complete")

    def test_healthy_execution_requires_explicit_opt_in(self):
        flags = self.execution()
        report = self.invoke([deployment(), replicas()], *flags[:-1], expected=2)
        self.assertIn("--allow-healthy", report["error"])
        self.assertFalse(self.patches)

    def test_reject_partial_replica_history(self):
        listing = replicas()
        listing["metadata"] = {"continue": "another-page"}
        report = self.invoke([deployment(), listing], expected=2)
        self.assertIn("incomplete", report["error"])
        self.assertFalse(self.patches)

    def test_reject_metadata_side_effects_before_and_after_write(self):
        flags = self.execution()
        for key in ("labels", "annotations"):
            modified = replacement()
            modified["metadata"].setdefault(key, {})["example.org/example"] = "private-value"
            report = self.invoke([deployment(), replicas(), modified], *flags, expected=2)
            self.assertEqual(report["write"], "not_attempted")
            self.assertIn("metadata", report["error"])
            report = self.invoke(
                [deployment(), replicas(), replacement(), modified], *flags, expected=2
            )
            self.assertEqual(report["write"], "acknowledged")
            self.assertIsNone(report["changed"])
        bookkeeping = replacement()
        bookkeeping["metadata"]["managedFields"] = [{"manager": "example"}]
        self.assertIn("preview_id", self.invoke([deployment(), replicas(), bookkeeping]))

    def test_wait_for_new_replica_goal_after_scaling(self):
        flags = self.execution()
        scaled = deployment(1, 3, 5)
        scaled["spec"]["replicas"] = 2
        ready = deepcopy(scaled)
        ready["status"].update(replicas=2, updatedReplicas=2, availableReplicas=2, readyReplicas=2)
        with patch("riskroll.rollback.time.sleep") as sleep:
            report = self.invoke(
                [deployment(), replicas(), replacement(), replacement(), scaled, ready], *flags
            )
        sleep.assert_called_once()
        self.assertTrue(report["scaled"])
        self.assertEqual(report["desired_replicas"], 2)
        self.assertEqual(report["verified_revision"], 3)

    def test_non_rollout_drift_is_not_success_or_supersession(self):
        flags = self.execution()
        edited = deployment(1, 3, 4)
        edited["spec"]["minReadySeconds"] = 10
        for obj in (edited, deployment(1, 3, 8)):
            report = self.invoke(
                [deployment(), replicas(), replacement(), replacement(), obj], *flags, expected=2
            )
            self.assertEqual(report["rollout"], "drift")

    def test_late_ready_read_never_verifies_and_budget_limits_command(self):
        flags = self.execution()
        with patch("riskroll.rollback.time.monotonic", side_effect=[0, 119, 129]):
            report = self.invoke(
                [deployment(), replicas(), replacement(), replacement(), deployment(1, 3, 4)],
                *flags,
                expected=2,
            )
        self.assertEqual(self.timeouts[-1], 1)
        self.assertEqual(report["write"], "acknowledged")
        self.assertEqual(report["rollout"], "unverified")
        self.assertIn("timed out", report["error"])

    def test_conflicting_availability_cannot_verify(self):
        flags = self.execution()
        conflict = deployment(1, 3, 4)
        conflict["status"]["unavailableReplicas"] = 1
        with patch("riskroll.rollback.time.monotonic", side_effect=[0, 1, 2, 121]):
            report = self.invoke(
                [deployment(), replicas(), replacement(), replacement(), conflict],
                *flags,
                expected=2,
            )
        self.assertEqual(report["observed_state"], "unknown")
        self.assertEqual(report["rollout"], "unverified")

    def test_conflicting_counts_override_failure_conditions(self):
        for condition, value in [("Progressing", "False"), ("ReplicaFailure", "True")]:
            obj = deployment()
            obj["status"]["unavailableReplicas"] = 1
            obj["status"]["conditions"].append({"type": condition, "status": value})
            for flags in ([], ["--execute", "--confirm", "old"]):
                report = self.invoke([obj], *flags, expected=2)
                self.assertEqual(report["source_health"]["state"], "unknown")
                self.assertEqual(report["write"], "not_attempted")
                self.assertNotIn("preview_id", report)
                self.assertFalse(self.patches)

    def test_scale_up_and_back_to_initial_target(self):
        flags = self.execution()
        for intermediate in (4, 5):
            bigger = deployment(1, 3, intermediate)
            bigger["spec"]["replicas"] = 2
            final = deployment(1, 3, intermediate + 1)
            with patch("riskroll.rollback.time.sleep"):
                report = self.invoke(
                    [deployment(), replicas(), replacement(), replacement(), bigger, final], *flags
                )
            self.assertEqual(report["replica_goals"], [1, 2, 1])
            self.assertEqual(report["desired_replicas"], 1)
            self.assertTrue(report["scaled"])
            self.assertEqual(report["rollout"], "complete")

    def test_verification_rejects_unreviewed_metadata_after_write(self):
        flags = self.execution()
        for field in ("annotations", "labels"):
            final = deployment(1, 3, 4)
            final["metadata"].setdefault(field, {})["example.org/change"] = "private-value"
            report = self.invoke(
                [deployment(), replicas(), replacement(), replacement(), final], *flags, expected=2
            )
            self.assertEqual(report["rollout"], "drift")
            self.assertEqual(report["desired_replicas"], 1)
            self.assertTrue(report["changed"])
            self.assertNotIn("verified_revision", report)

    def test_typed_history_without_repeated_types(self):
        typed = replicas()
        typed.update(kind="ReplicaSetList", apiVersion="apps/v1")
        for item in typed["items"]:
            del item["kind"], item["apiVersion"]
        report = self.invoke([deployment(), typed, replacement()])
        self.assertEqual(report["to_revision"], 1)
        for key, value in [("kind", "StatefulSet"), ("apiVersion", "v1")]:
            wrong = deepcopy(typed)
            wrong["items"][0][key] = value
            self.invoke([deployment(), wrong], expected=2)
            self.assertFalse(self.patches)
        typed.update(kind="List", apiVersion="v1")
        self.invoke([deployment(), typed], expected=2)
        self.assertFalse(self.patches)

    def test_template_with_no_labels(self):
        obj, listing, preview = deployment(), replicas(), replacement()
        for item in (obj, preview):
            item["spec"]["template"]["metadata"] = {}
            item["spec"]["selector"] = {
                "matchExpressions": [{"key": "absent", "operator": "DoesNotExist"}]
            }
        for rs in listing["items"]:
            del rs["spec"]["template"]["metadata"]["labels"]["app"]
        report = self.invoke([obj, listing, preview])
        self.assertIn("preview_id", report)
        self.assertNotIn("metadata", self.patches[0][-1]["value"])

    def test_ambiguous_source_never_previews_or_applies(self):
        missing = deployment()
        del missing["spec"]["replicas"]
        partial = deployment()
        partial["status"]["conditions"] = [
            {"type": "Progressing", "status": "True", "reason": "ReplicaSetUpdated"}
        ]
        contradictory = deployment()
        contradictory["status"]["conditions"] = [
            {"type": "Available", "status": "False"},
            {"type": "Progressing", "status": "True", "reason": "NewReplicaSetAvailable"},
        ]
        invalid = deployment()
        invalid["status"]["conditions"][0]["reason"] = "MinimumReplicasUnavailable"
        for obj in [missing, partial, contradictory, invalid]:
            for flags in ([], ["--execute", "--confirm", "old", "--allow-healthy"]):
                report = self.invoke([obj], *flags, expected=2)
                self.assertEqual(report["write"], "not_attempted")
                self.assertEqual(len(self.calls), 1)
                self.assertFalse(self.patches)

    def test_poll_through_scale_up_capacity_shortfall(self):
        flags = self.execution()
        scaling = deployment(1, 3, 4)
        scaling["spec"]["replicas"] = 4
        scaling["status"].update(
            replicas=4,
            updatedReplicas=4,
            unavailableReplicas=3,
            conditions=[
                {"type": "Available", "status": "False"},
                {"type": "Progressing", "status": "True", "reason": "NewReplicaSetAvailable"},
            ],
        )
        recovered = deepcopy(scaling)
        recovered["status"].update(readyReplicas=4, availableReplicas=4, unavailableReplicas=0)
        recovered["status"]["conditions"][0]["status"] = "True"
        replies = [deployment(), replicas(), replacement(), replacement(), scaling]
        with patch("riskroll.rollback.time.sleep") as sleep:
            report = self.invoke([*replies, recovered], *flags)
        sleep.assert_called_once()
        self.assertEqual(report["replica_goals"], [1, 4])
        self.assertEqual(report["rollout"], "complete")
        self.assertEqual(len(self.patches), 2)
        with patch("riskroll.rollback.time.monotonic", side_effect=[0, 1, 2, 121]):
            report = self.invoke(replies, *flags, expected=2)
        self.assertEqual(report["rollout"], "unverified")
        self.assertEqual(report["observed_state"], "degraded")
        self.assertIn("timed out", report["error"])

    def test_inherited_deadline_can_recover_but_new_failure_stops(self):
        failed = deployment()
        failed["status"].update(
            readyReplicas=0,
            availableReplicas=0,
            conditions=[
                {"type": "Available", "status": "False"},
                {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded"},
            ],
        )
        draining = deployment(1, 3, 3)
        draining["status"] = {**failed["status"], "observedGeneration": 3, "updatedReplicas": 0}
        # A new deadline failure is conclusive when the source was healthy.
        flags = self.execution()
        report = self.invoke(
            [deployment(), replicas(), replacement(), replacement(), draining], *flags, expected=2
        )
        self.assertEqual(report["rollout"], "degraded")
        after = replacement()
        final = deployment(1, 3, 3)
        for obj in [failed, draining, after, final]:
            obj["spec"]["strategy"] = {"type": "Recreate"}
        preview = self.invoke([failed, replicas(), after])
        with patch("riskroll.rollback.time.sleep") as sleep:
            report = self.invoke(
                [failed, replicas(), after, after, draining, final],
                "--execute",
                "--confirm",
                preview["preview_id"],
            )
        sleep.assert_called_once()
        self.assertEqual(report["rollout"], "complete")
        self.assertEqual(len(self.patches), 2)

    def test_scale_to_zero_reports_actual_goal_before_stopping(self):
        flags = self.execution()
        partial = deployment(1, 3, 3)
        partial["status"]["updatedReplicas"] = 0
        zero = deployment(1, 3, 4)
        zero["spec"]["replicas"] = 0
        zero["status"] = {"observedGeneration": 4}
        with patch("riskroll.rollback.time.sleep"):
            result = self.invoke(
                [deployment(), replicas(), replacement(), replacement(), partial, zero],
                *flags,
                expected=2,
            )
        self.assertEqual(result["desired_replicas"], 0)
        self.assertEqual(result["replica_goals"], [1, 0])
        self.assertEqual(result["observed_state"], "scaled_down")
        self.assertEqual(result["rollout"], "unverified")
        self.assertNotIn("verified_revision", result)
        self.invoke([zero], expected=2)
        self.assertFalse(self.patches)
