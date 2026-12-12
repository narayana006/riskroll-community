# Security

## Reporting a problem

Please report security problems privately through GitHub's "Report a vulnerability" button on this repository's Security tab. Do not open a public issue for a suspected vulnerability.

Include the version (`riskroll --version`), the command you ran, and the smallest input that shows the problem.

## What to know before running it

- `riskroll status --file` reads a local file and makes no network connections.
- `riskroll status --kubeconfig` and `riskroll rollback` call `kubectl` with the kubeconfig, context and namespace you name. Nothing else is contacted.
- `riskroll rollback` changes nothing unless you add `--execute`. Without it, the rollback is only validated by the API server (`--dry-run=server`).
- Use credentials limited to the namespace you are working in.
- Snapshots and output can contain names of your workloads and images. Treat them with the same care as your cluster configuration.
