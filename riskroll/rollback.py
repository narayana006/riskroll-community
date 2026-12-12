"""Manual Deployment rollback: preview by default, change only with --execute."""

from .inputs import InputError, decode, integer, mapping
from .kube import Kubernetes, resource_name


def manual_rollback(args):
    if not args.context or not args.namespace:
        raise InputError("rollback requires --kubeconfig, --context and --namespace")
    name = resource_name(args.deployment, "deployment name")
    api = Kubernetes(args.kubeconfig, args.context, args.namespace)
    target = "deployment/" + name
    undo = ["rollout", "undo", target]
    if args.to_revision is not None:
        undo.append("--to-revision=" + str(integer(args.to_revision, "--to-revision", 1)))
    history = api.command("rollout", "history", target).strip()
    result = {
        "source": {"type": "cluster", "context": args.context, "namespace": args.namespace},
        "deployment": name,
        "to_revision": args.to_revision if args.to_revision is not None else "previous",
        "history": history.splitlines(),
    }
    if not args.execute:
        preview = api.command(*undo, "--dry-run=server", "-o", "json")
        mapping(decode(preview, "kubectl dry-run output"), "dry-run response")
        result.update(mode="preview", changed=False)
        result["next_step"] = "re-run with --execute to apply this rollback"
        return result
    result["output"] = api.command(*undo).strip()
    api.command("rollout", "status", target, "--timeout=120s", "--request-timeout=125s")
    result.update(mode="execute", changed=True, rollout="complete")
    return result
