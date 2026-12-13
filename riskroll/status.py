"""Read-only inspection of Kubernetes Deployment controller observations."""

from .inputs import InputError, array, complete_list, decode, integer, mapping, read_json, word
from .kube import Kubernetes, resource_name

# Only validate standard pairs. Controllers may add other reasons.
REASON_STATUS = {
    "Available": {"MinimumReplicasAvailable": "True", "MinimumReplicasUnavailable": "False"},
    "Progressing": {
        "ProgressDeadlineExceeded": "False",
        "ReplicaSetCreateError": "False",
        "NewReplicaSetAvailable": "True",
        "NewReplicaSetCreated": "True",
        "FoundNewReplicaSet": "True",
        "ReplicaSetUpdated": "True",
        "DeploymentPaused": "Unknown",
        "DeploymentResumed": "Unknown",
    },
    "ReplicaFailure": {"FailedCreate": "True", "FailedDelete": "True"},
}


def rollout_state(meta, paused, generation, observed, replicas, conditions, reasons):
    desired = replicas["desired"]
    if desired is None:
        return "unknown"
    if meta.get("deletionTimestamp"):
        return "terminating"
    if observed != generation:
        return "unknown"
    total = replicas["replicas"]
    complete_counts = all(
        replicas[k] == desired
        for k in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas")
    )
    # Check the evidence before trusting even an explicit failure condition.
    # Surge can raise total above desired. Compare subsets to the actual total.
    if (
        replicas["availableReplicas"] > replicas["readyReplicas"]
        or replicas["readyReplicas"] > total
        or replicas["updatedReplicas"] > total
        or (complete_counts and replicas["unavailableReplicas"])
    ):
        return "unknown"

    for kind, reason in reasons.items():
        expected = REASON_STATUS.get(kind, {}).get(reason)
        if expected is not None and conditions[kind] != expected:
            return "unknown"
    available = conditions.get("Available")
    if desired and (
        available is None or (available == "False" and replicas["availableReplicas"] >= desired)
    ):
        return "unknown"
    progress_reason = reasons.get("Progressing")
    progressing = conditions.get("Progressing")
    normal_pause = paused and progress_reason == "DeploymentPaused"
    if (
        conditions.get("Available") == "Unknown"
        or conditions.get("ReplicaFailure") == "Unknown"
        or (progressing == "Unknown" and not normal_pause)
    ):
        return "unknown"
    # Kubernetes preserves a missed deadline when an operator pauses a rollout.
    if conditions.get("ReplicaFailure") == "True" or progressing == "False":
        return "degraded"
    # A completed rollout can retain its completion reason after losing availability.
    if (
        desired
        and conditions.get("Available") == "False"
        and progressing == "True"
        and progress_reason == "NewReplicaSetAvailable"
    ):
        return "degraded"
    if paused:
        return "paused"
    # Without a progress deadline the controller can omit Progressing altogether.
    # Below minimum availability there is then no evidence of an active rollout.
    if desired and available == "False" and progressing is None:
        return "unknown"
    if complete_counts:
        if desired == 0:
            return "scaled_down"
        return "ready" if conditions.get("Available") == "True" else "unknown"
    return "progressing"


def deployment_row(item, typed_list):
    item = mapping(item, "deployment")
    if (
        item.get("kind", "Deployment" if typed_list else None) != "Deployment"
        or item.get("apiVersion", "apps/v1" if typed_list else None) != "apps/v1"
    ):
        raise InputError("expected an apps/v1 Deployment")
    meta = mapping(item.get("metadata"), "metadata")
    spec = mapping(item.get("spec"), "spec")
    status = mapping(item.get("status", {}), "status")
    generation = integer(meta.get("generation"), "metadata.generation", 1)
    observed = status.get("observedGeneration")
    if observed is not None:
        observed = integer(observed, "status.observedGeneration")
    paused = spec.get("paused", False)
    if not isinstance(paused, bool):
        raise InputError("spec.paused must be a boolean")
    replicas = {
        "desired": integer(spec["replicas"], "spec.replicas") if "replicas" in spec else None,
        **{
            k: integer(status.get(k, 0), "status." + k)
            for k in (
                "replicas",
                "updatedReplicas",
                "readyReplicas",
                "availableReplicas",
                "unavailableReplicas",
            )
        },
    }
    conditions = {}
    reasons = {}
    evidence = []
    for raw in array(status.get("conditions", []), "status.conditions"):
        c = mapping(raw, "condition")
        kind = word(c.get("type"), "condition.type")
        value = c.get("status")
        if kind in conditions or value not in ("True", "False", "Unknown"):
            raise InputError("duplicate condition or invalid condition status")
        if "reason" in c and not isinstance(c["reason"], str):
            raise InputError("condition reason must be a string")
        reasons[kind] = c.get("reason")
        conditions[kind] = value
        evidence.append({"type": kind, "status": value, "reason": c.get("reason")})
    return {
        "namespace": resource_name(meta.get("namespace"), "namespace"),
        "name": resource_name(meta.get("name"), "deployment name"),
        "generation": generation,
        "uid": meta.get("uid"),
        "resource_version": meta.get("resourceVersion"),
        "observed_generation": observed,
        "state": rollout_state(meta, paused, generation, observed, replicas, conditions, reasons),
        "replicas": replicas,
        "conditions": sorted(evidence, key=lambda c: c["type"]),
    }


def pod_row(item):
    if item.get("apiVersion") != "v1":
        raise InputError("expected a v1 Pod")
    meta = mapping(item.get("metadata"), "Pod.metadata")
    status = mapping(item.get("status", {}), "Pod.status")
    conditions = []
    for raw in array(status.get("conditions", []), "Pod conditions"):
        c = mapping(raw, "Pod condition")
        conditions.append(
            {"type": c.get("type"), "status": c.get("status"), "reason": c.get("reason")}
        )
    containers = []
    for key, group in (("initContainerStatuses", "init"), ("containerStatuses", "app")):
        for raw in array(status.get(key, []), key):
            container = mapping(raw, "container status")
            state = mapping(container.get("state", {}), "container state")
            if len(state) > 1:
                raise InputError("container reports multiple current states")
            current = next(iter(state), None)
            details = mapping(state[current], "container state details") if current else {}
            last = mapping(container.get("lastState", {}), "last container state")
            previous = mapping(last.get("terminated", {}), "previous termination")
            containers.append(
                {
                    "group": group,
                    "name": word(container.get("name"), "container name"),
                    "state": current,
                    "reason": details.get("reason"),
                    "exit_code": details.get("exitCode"),
                    "ready": container.get("ready"),
                    "restarts": container.get("restartCount"),
                    "previous_termination": (
                        {"reason": previous.get("reason"), "exit_code": previous.get("exitCode")}
                        if previous
                        else None
                    ),
                }
            )
    return {
        "namespace": resource_name(meta.get("namespace"), "namespace"),
        "name": resource_name(meta.get("name"), "pod name"),
        "phase": status.get("phase"),
        "reason": status.get("reason"),
        "conditions": conditions,
        "containers": containers,
    }


def deployment_status(args):
    if args.file is not None:
        if args.context is not None or args.namespace is not None:
            raise InputError("--context and --namespace apply only to live cluster reads")
        raw, digest = read_json(args.file)
        source = {"type": "snapshot", "sha256": digest}
    else:
        if not args.context or not args.namespace:
            raise InputError("live status requires --kubeconfig, --context and --namespace")
        api = Kubernetes(args.kubeconfig, args.context, args.namespace)
        resources = "deployments.apps,pods" if args.include_pods else "deployments.apps"
        raw = decode(api.command("get", resources, "-o", "json"), "kubectl output")
        source = {"type": "cluster", "context": args.context, "namespace": args.namespace}
    obj = mapping(raw, "Kubernetes response")
    kind = obj.get("kind")
    if args.include_pods and kind != "List":
        raise InputError("--include-pods requires a combined kubectl List of Deployments and Pods")
    if kind == "Deployment":
        items = [obj]
    elif (obj.get("apiVersion"), kind) in (("apps/v1", "DeploymentList"), ("v1", "List")):
        items = complete_list(obj)
    else:
        raise InputError("expected a Deployment, DeploymentList, or kubectl List")
    resources = {"deployments": []}
    if args.include_pods:
        resources["pods"] = []
    for raw_item in items:
        item = mapping(raw_item, "Kubernetes object")
        if kind == "List" and item.get("kind") == "Pod":
            if not args.include_pods:
                raise InputError("combined Deployment and Pod list requires --include-pods")
            resources["pods"].append(pod_row(item))
        else:
            resources["deployments"].append(deployment_row(item, kind == "DeploymentList"))
    for rows in resources.values():
        if args.file is None and any(row["namespace"] != args.namespace for row in rows):
            raise InputError("Kubernetes returned an object outside the requested namespace")
        rows.sort(key=lambda r: (r["namespace"], r["name"]))
    return {"source": source, **resources}


def evaluate_gate(rows, args):
    """Evaluate Deployment observations only. A Pod need not belong to a release."""
    expected = set()
    for item in args.expect:
        namespace, sep, name = item.partition("/")
        if not sep:
            raise InputError("--expect requires NAMESPACE/NAME")
        resource_name(namespace, "namespace")
        resource_name(name, "deployment name")
        expected.add(item)

    seen = set()
    failures = []
    for row in rows:
        key = f"{row['namespace']}/{row['name']}"
        if key in seen:
            raise InputError(f"duplicate Deployment {key}")
        seen.add(key)
        state = row["state"]
        strict = args.require_ready or key in expected
        counts = row["replicas"]
        zero_available = bool(counts["desired"]) and counts["availableReplicas"] == 0
        if (strict and state != "ready") or (
            args.fail_on_unhealthy and (state in ("unknown", "degraded") or zero_available)
        ):
            failure = {"deployment": key, "state": state}
            if args.fail_on_unhealthy and zero_available:
                failure["reason"] = "zero_available_replicas"
            failures.append(failure)
    for key in sorted(expected - seen):
        failures.append({"deployment": key, "state": "missing"})
    if not rows and not expected:
        failures.append({"state": "no_deployments"})
    return {
        "passed": not failures,
        "failures": failures,
        "policy": {
            "expect": sorted(expected),
            "require_ready": args.require_ready,
            "fail_on_unhealthy": args.fail_on_unhealthy,
        },
    }
