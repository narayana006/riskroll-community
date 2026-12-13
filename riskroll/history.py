"""Resolve a concrete template from ReplicaSets controlled by one Deployment."""

import hashlib
import json
from copy import deepcopy

from .inputs import InputError, array, complete_list, integer, mapping, word
from .kube import resource_name

REVISION = "deployment.kubernetes.io/revision"


def fingerprint(data):
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def revision(meta):
    value = mapping(meta.get("annotations"), "annotations").get(REVISION)
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 19:
        raise InputError("missing or invalid Deployment revision")
    return integer(int(value), "revision", 1)


def images(template):
    """Only emit container names and images. Other changes are covered by the hash."""
    spec = mapping(template.get("spec"), "Pod spec")
    result = {}
    for key in ("containers", "initContainers"):
        containers = array(spec.get(key, []), key)
        if key == "containers" and not containers:
            raise InputError("missing Pod containers")
        for entry in containers:
            c = mapping(entry, "container")
            name = word(c.get("name"), "container name")
            if name in result:
                raise InputError("duplicate container name")
            result[name] = word(c.get("image"), "image")
    return result


def changed_fields(before, after):
    """Show field names down to container fields, without printing nested values."""
    paths = []
    for group in ("metadata", "spec"):
        a, b = before.get(group, {}), after.get(group, {})
        for key in sorted(a.keys() | b.keys()):
            if a.get(key) == b.get(key):
                continue
            if key in ("initContainers", "containers") and group == "spec":
                old = {item["name"]: item for item in a.get(key, [])}
                new = {item["name"]: item for item in b.get(key, [])}
                if list(old) == list(new):
                    for name, c in old.items():
                        for field in sorted(c.keys() | new[name].keys()):
                            if c.get(field) != new[name].get(field):
                                paths.append(f"spec.{key}[{name}].{field}")
                    continue
            paths.append(f"{group}.{key}")
    return paths


def pod_template(obj, *, replica_set=False):
    template = deepcopy(mapping(mapping(obj.get("spec"), "spec").get("template"), "template"))
    metadata = mapping(template.get("metadata", {}), "template metadata")
    labels = mapping(metadata.get("labels", {}), "labels")
    if replica_set:
        labels.pop("pod-template-hash", None)
    if not labels:
        metadata.pop("labels", None)
    if not metadata:
        template.pop("metadata", None)
    images(template)
    return template


def deployment(obj, namespace, name, *, allow_zero=False):
    meta = mapping(obj.get("metadata"), "Deployment metadata")
    if (obj.get("apiVersion"), obj.get("kind"), meta.get("namespace"), meta.get("name")) != (
        "apps/v1",
        "Deployment",
        namespace,
        name,
    ):
        raise InputError("unexpected Deployment identity")
    word(meta.get("uid"), "Deployment UID")
    word(meta.get("resourceVersion"), "resourceVersion")
    integer(meta.get("generation"), "generation", 1)
    spec = mapping(obj.get("spec"), "Deployment spec")
    if meta.get("deletionTimestamp") or spec.get("paused", False) is not False:
        raise InputError("cannot roll back a terminating or paused Deployment")
    integer(spec.get("replicas"), "spec.replicas", 0 if allow_zero else 1)
    return meta


def resolve_history(listing, meta, current, requested):
    if (listing.get("apiVersion"), listing.get("kind")) not in (
        ("v1", "List"),
        ("apps/v1", "ReplicaSetList"),
    ):
        raise InputError("expected a ReplicaSet list")
    typed = listing["kind"] == "ReplicaSetList"
    history = {}
    for item in complete_list(listing):
        rs = mapping(item, "ReplicaSet")
        info = mapping(rs.get("metadata"), "ReplicaSet metadata")
        owners = array(info.get("ownerReferences", []), "ownerReferences")
        controllers = [o for o in owners if mapping(o, "owner").get("controller") is True]
        if not any(o.get("uid") == meta["uid"] for o in controllers):
            continue
        if (
            len(controllers) != 1
            or controllers[0].get("kind") != "Deployment"
            or controllers[0].get("name") != meta["name"]
            or info.get("namespace") != meta["namespace"]
            or rs.get("apiVersion", "apps/v1" if typed else None) != "apps/v1"
            or rs.get("kind", "ReplicaSet" if typed else None) != "ReplicaSet"
        ):
            raise InputError("unexpected ReplicaSet identity")
        if info.get("deletionTimestamp"):
            continue
        number = revision(info)
        if number in history:
            raise InputError("ambiguous ReplicaSet revision")
        history[number] = (
            word(info.get("uid"), "ReplicaSet UID"),
            resource_name(info.get("name"), "ReplicaSet name"),
            pod_template(rs, replica_set=True),
        )
    source = revision(meta)
    if not history or max(history) != source or history[source][2] != current:
        raise InputError("Deployment and ReplicaSet history disagree, retry after reconciliation")
    target = (
        requested
        if requested is not None
        else max((r for r in history if r < source), default=None)
    )
    if target not in history:
        raise InputError("requested or previous revision is unavailable")
    return history, source, target
