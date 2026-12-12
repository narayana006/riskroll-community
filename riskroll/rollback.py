"""Preview a conditional Pod-template replacement, then verify the resulting rollout."""

import json
import tempfile
import time
from pathlib import Path

from .history import (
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


def read(api, resource):
    return mapping(decode(api.command("get", resource, "-o", "json"), resource), resource)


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


def check_replacement(obj, meta, expected_spec):
    actual = deployment(obj, meta["namespace"], meta["name"])
    if actual["uid"] != meta["uid"] or obj["spec"] != expected_spec:
        raise InputError("server returned a different Deployment or template")
    if actual["generation"] != meta["generation"] + 1:
        raise InputError("unexpected generation after template replacement")


def verify(api, resource, applied, result):
    """Pin every observation to the expected Deployment, spec and new revision."""
    deadline = time.monotonic() + 120
    base = applied["metadata"]
    old = result["from_revision"]
    expected = old + 1
    result["expected_revision"] = expected
    while True:
        obj = read(api, resource)
        meta = deployment(obj, api.namespace, result["deployment"])
        number = revision(meta)
        # The controller can increment generation once for the revision annotation.
        if (
            meta["uid"] != base["uid"]
            or obj["spec"] != applied["spec"]
            or number not in (old, expected)
            or meta["generation"] not in (base["generation"], base["generation"] + 1)
        ):
            result["rollout"] = "superseded"
            raise InputError("Deployment changed while verifying rollback")
        row = deployment_row(obj, False)
        result["observed_state"] = row["state"]
        if number == expected and row["observed_generation"] == meta["generation"]:
            if row["state"] == "ready":
                result.update(rollout="complete", verified_revision=number)
                return
            if row["state"] == "degraded":
                result["rollout"] = "degraded"
                raise InputError("restored Deployment is degraded")
        if time.monotonic() >= deadline:
            raise InputError("timed out waiting for the restored Deployment to become ready")
        time.sleep(1)


def perform(api, args, result):
    name = resource_name(args.deployment, "deployment name")
    if (args.execute and not args.confirm) or (not args.execute and args.confirm is not None):
        raise InputError("execution requires both --execute and --confirm PREVIEW_ID")
    requested = args.to_revision
    if requested is not None:
        integer(requested, "--to-revision", 1)
    resource = "deployment/" + name
    obj = read(api, resource)
    meta = deployment(obj, api.namespace, name)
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

    result["phase"] = "validate"
    preview = patch_template(api, resource, meta, desired, preview=True)
    expected_spec = {**obj["spec"], "template": desired}
    check_replacement(preview, meta, expected_spec)
    if not args.execute:
        result.update(
            phase="previewed",
            preview_id=plan,
            next_step=f"review the target, then repeat with --execute --confirm {plan}",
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
