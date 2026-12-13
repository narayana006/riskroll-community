"""Preview a conditional Pod-template replacement, then verify the resulting rollout."""

import json
import tempfile
import time
from pathlib import Path

from .history import (
    REVISION,
    changed_fields,
    deployment,
    fingerprint,
    images,
    pod_template,
    resolve_history,
    revision,
)
from .inputs import InputError, decode, integer, mapping
from .kube import Kubernetes, resource_name
from .status import deployment_row


def read(api, resource, *, timeout=135):
    raw = api.command("get", resource, "-o", "json", timeout=timeout)
    return mapping(decode(raw, resource), resource)


def patch_template(api, resource, meta, template, *, preview):
    # Guard the write itself, including changes between the last read and the patch.
    operations = [
        {"op": "test", "path": "/metadata/" + key, "value": meta[key]}
        for key in ("uid", "generation", "resourceVersion")
    ]
    operations.append({"op": "replace", "path": "/spec/template", "value": template})
    # Keep the full template out of argv, diagnostic output and the public report.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "patch.json"
        path.write_text(json.dumps(operations, allow_nan=False), encoding="utf-8")
        args = ["patch", resource, "--type=json", "--patch-file", str(path), "-o", "json"]
        if preview:
            args.append("--dry-run=server")
        try:
            response = api.command(*args)
        except (InputError, UnicodeError) as exc:
            raise InputError("patch failed or conflicted, check Deployment state") from exc
    return mapping(decode(response, "patch response"), "patch response")


def reviewed_metadata(meta):
    # Strip only server bookkeeping. Do not print labels or annotations.
    ignored = {"generation", "resourceVersion", "managedFields", "creationTimestamp"}
    return {k: v for k, v in meta.items() if k not in ignored}


def verification_metadata(meta):
    """The controller advances the revision separately from other metadata."""
    stable = reviewed_metadata(meta)
    stable["annotations"] = {
        k: v for k, v in mapping(meta.get("annotations"), "annotations").items() if k != REVISION
    }
    return stable


def check_replacement(obj, meta, expected_spec):
    actual = deployment(obj, meta["namespace"], meta["name"])
    actual_spec = {**obj["spec"], "template": pod_template(obj)}
    if actual["uid"] != meta["uid"] or actual_spec != expected_spec:
        raise InputError("server returned a different Deployment or template")
    if reviewed_metadata(actual) != reviewed_metadata(meta):
        raise InputError("unexpected Deployment metadata change during template replacement")
    if actual["generation"] != meta["generation"] + 1:
        raise InputError("unexpected generation after template replacement")


def remaining(deadline):
    budget = deadline - time.monotonic()
    if budget <= 0:
        raise InputError("timed out waiting for the restored Deployment to become ready")
    return budget


def failure_signals(conditions):
    """A prior failure can remain visible while the new ReplicaSet starts."""
    return {
        (c["type"], c["reason"])
        for c in conditions
        if (c["type"], c["status"]) in {("Progressing", "False"), ("ReplicaFailure", "True")}
    }


def verify(api, resource, applied, result):
    """Verify the restored revision and template against the current replica goal."""
    deadline = time.monotonic() + 120
    base = applied["metadata"]
    old = result["from_revision"]
    expected = old + 1
    result["expected_revision"] = expected
    inherited = failure_signals(result["source_health"]["conditions"])
    scale_history = [applied["spec"]["replicas"]]
    result["replica_goals"] = scale_history
    last_generation = base["generation"]
    last_revision = old
    stable_metadata = verification_metadata(base)
    while True:
        obj = read(api, resource, timeout=remaining(deadline))
        remaining(deadline)
        meta = deployment(obj, api.namespace, result["deployment"], allow_zero=True)
        number = revision(meta)
        if (
            meta["uid"] != base["uid"]
            or obj["spec"].get("template") != applied["spec"]["template"]
            or number not in (old, expected)
            or number < last_revision
        ):
            result["rollout"] = "superseded"
            raise InputError("another rollout replaced the reviewed Deployment or template")
        desired = obj["spec"]["replicas"]
        if desired != scale_history[-1]:
            scale_history.append(desired)
        row = deployment_row(obj, False)
        result.update(
            observed_state=row["state"], desired_replicas=desired, scaled=len(scale_history) > 1
        )
        if desired == 0:
            result["observed_state"] = "scaled_down"
            raise InputError("Deployment was scaled to zero, cannot verify recovery")
        # Allow an increment for each observed scale transition and at most
        # one for the controller revision. Reject unrelated configuration edits.
        if (
            {**applied["spec"], "replicas": desired} != {**obj["spec"], "replicas": desired}
            or verification_metadata(meta) != stable_metadata
            or meta["generation"] < last_generation
            or meta["generation"] > base["generation"] + len(scale_history)
        ):
            result["rollout"] = "drift"
            raise InputError("Deployment changed beyond the expected revision or scale update")
        last_generation = meta["generation"]
        last_revision = number
        if number == expected and row["observed_generation"] == meta["generation"]:
            if row["state"] == "ready":
                remaining(deadline)
                result.update(rollout="complete", verified_revision=number)
                return
            # A temporary capacity shortfall or a carried-over deadline is
            # inconclusive. Poll within the same budget, never repeat the patch.
            signals = failure_signals(row["conditions"])
            if row["state"] == "degraded" and signals - inherited:
                result["rollout"] = "degraded"
                raise InputError("restored Deployment reports a new failure")
            inherited.intersection_update(signals)
        time.sleep(min(1, remaining(deadline)))


def perform(api, args, result):
    name = resource_name(args.deployment, "deployment name")
    if (args.execute and not args.confirm) or (not args.execute and args.confirm is not None):
        raise InputError("execution requires both --execute and --confirm PREVIEW_ID")
    if args.allow_healthy and not args.execute:
        raise InputError("--allow-healthy is only used with --execute")
    requested = args.to_revision
    if requested is not None:
        integer(requested, "--to-revision", 1)
    resource = "deployment/" + name
    obj = read(api, resource)
    meta = deployment(obj, api.namespace, name)
    row = deployment_row(obj, False)
    health = {k: row[k] for k in ("state", "replicas", "conditions")}
    result["source_health"] = health
    if row["state"] not in ("ready", "degraded", "progressing"):
        raise InputError(
            "missing, stale or inconsistent Deployment health, review a fresh observation"
        )
    current = pod_template(obj)
    history, source, target = resolve_history(
        read(api, "replicasets.apps"), meta, current, requested
    )
    target_uid, _, desired = history[target]
    result.update(
        changed_fields=changed_fields(current, desired),
        uid=meta["uid"],
        generation=meta["generation"],
        from_revision=source,
        to_revision=target,
        history=[{"revision": n, "replica_set": history[n][1]} for n in sorted(history)],
        current={"images": images(current), "sha256": fingerprint(current)},
        target={"images": images(desired), "sha256": fingerprint(desired)},
    )
    # Exclude resourceVersion from the confirmation so status refreshes don't
    # invalidate a preview. The atomic patch tests the latest observed version.
    plan = fingerprint(
        {
            "source": result["source"],
            "health": health,
            "metadata": reviewed_metadata(meta),
            "uid": meta["uid"],
            "name": name,
            "generation": meta["generation"],
            "from": source,
            "to": target,
            "target_uid": target_uid,
            "current": result["current"],
            "target": result["target"],
        }
    )
    if args.execute and args.confirm != plan:
        raise InputError("stale or mismatched preview, review a new preview before executing")
    if current == desired:
        result.update(phase="unchanged", rollout="skipped", next_step="template already matches")
        return

    healthy = row["state"] == "ready"
    if args.execute and healthy and not args.allow_healthy:
        raise InputError("Deployment is ready, elective rollback requires --allow-healthy")
    result["phase"] = "validate"
    preview = patch_template(api, resource, meta, desired, preview=True)
    expected_spec = {**obj["spec"], "template": desired}
    check_replacement(preview, meta, expected_spec)
    if not args.execute:
        result.update(
            phase="previewed",
            preview_id=plan,
            next_step=f"review source health and target, then repeat with --execute --confirm {plan}"
            + (" --allow-healthy" if healthy else ""),
        )
        return

    result.update(phase="apply", changed=None, write="unknown", rollout="unverified")
    applied = patch_template(api, resource, meta, desired, preview=False)
    result["write"] = "acknowledged"
    check_replacement(applied, meta, expected_spec)
    result.update(phase="verify", changed=True)
    verify(api, resource, applied, result)
    result["phase"] = "complete"


def manual_rollback(args):
    result = {
        "mode": "execute" if args.execute else "preview",
        "source": {"type": "cluster", "context": args.context, "namespace": args.namespace},
        "deployment": args.deployment,
        "phase": "inspect",
        "write": "not_attempted",
        "changed": False,
        "rollout": "not_started",
    }
    try:
        if not args.context or not args.namespace:
            raise InputError("rollback requires --kubeconfig, --context and --namespace")
        api = Kubernetes(args.kubeconfig, args.context, args.namespace)
        perform(api, args, result)
    except (InputError, OSError, UnicodeError, KeyboardInterrupt) as exc:
        result["error"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else str(exc)
        if result["write"] != "not_attempted":
            result["next_step"] = "inspect the live Deployment and revision before any retry"
    return result
