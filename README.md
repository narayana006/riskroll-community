# RiskRoll Community

[![PyPI](https://img.shields.io/pypi/v/riskroll)](https://pypi.org/project/riskroll/)
[![Python](https://img.shields.io/pypi/pyversions/riskroll)](https://pypi.org/project/riskroll/)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)
[![Website](https://img.shields.io/badge/website-riskroll--site.vercel.app-34d399)](https://riskroll-site.vercel.app)

[![RiskRoll Community in 60 seconds: find what's broken, preview a rollback, roll back safely, and gate CI](docs/demo.gif)](https://riskroll-site.vercel.app/#community)

▶ [Watch the narrated video with sound](https://riskroll-site.vercel.app/#community)

**See which Kubernetes Deployments are unhealthy and why, and roll one back safely, from one small command-line tool.**

RiskRoll Community reads your Deployments and Pods and reports plainly what is wrong: missed progress deadlines, crash loops, image-pull errors and Pods that cannot be scheduled. When you need to undo a release, `riskroll rollback` shows you what will happen first and changes nothing until you add `--execute`.

- Python 3.11 or later, **no third-party dependencies**
- Uses your existing `kubectl`, kubeconfig and permissions
- **Read-only by default.** Nothing in the cluster changes unless you ask
- JSON output that works in scripts and CI pipelines

## Install

```bash
pip install riskroll
```

## Try it without a cluster

The repository includes a saved snapshot of one broken Deployment and its Pod.

```bash
riskroll status --file examples/deployments-and-pods.json --include-pods
```

RiskRoll reports the Deployment `web` as `degraded` (reason `ProgressDeadlineExceeded`) and its Pod as stuck in `CrashLoopBackOff` after 7 restarts.

## Check a live namespace

```bash
riskroll status --kubeconfig ~/.kube/config --context my-context --namespace my-app
```

Add `--include-pods` to see Pod scheduling failures and container states such as `CrashLoopBackOff` or `ImagePullBackOff`.

Each Deployment gets one state:

| State | Meaning |
|---|---|
| `ready` | All desired replicas are updated and available |
| `progressing` | A rollout is still under way |
| `degraded` | Kubernetes reports a missed progress deadline or a replica failure |
| `paused` | The rollout is paused |
| `scaled_down` | Zero replicas are requested |
| `terminating` | The Deployment is being deleted |
| `unknown` | The controller has not yet observed the latest change, or a condition is unknown |

### Use it as a CI gate

```bash
riskroll status --kubeconfig ~/.kube/config --context prod --namespace my-app --fail-on-unhealthy
```

The command exits with `1` when any Deployment is `degraded` or `unknown`, so a pipeline can stop before the next step.

### Review offline

Save a snapshot and inspect it later, or share it with a colleague:

```bash
kubectl --context my-context --namespace my-app get deployments.apps,pods -o json > snapshot.json
riskroll status --file snapshot.json --include-pods
```

## Roll back a Deployment

Preview first (the default). RiskRoll shows the revision history and asks the Kubernetes API server to validate the rollback without applying it:

```bash
riskroll rollback web --kubeconfig ~/.kube/config --context my-context --namespace my-app
```

Apply it when you are sure:

```bash
riskroll rollback web --kubeconfig ~/.kube/config --context my-context --namespace my-app --execute
```

Add `--to-revision N` to choose a specific revision. With `--execute`, RiskRoll waits until the rollout completes.

> Rolling back a Deployment restores its Pod template only. It does not reverse database migrations, configuration in other systems or any other side effects of the release.

## Permissions

| Command | Kubernetes permissions needed in the namespace |
|---|---|
| `status` | `list` Deployments (and Pods with `--include-pods`) |
| `rollback` (preview) | `get`, `list` Deployments and ReplicaSets; `patch` Deployments for the server-side dry run |
| `rollback --execute` | the same, plus `watch` for the rollout status |

Use credentials limited to the namespace you are working in.

## How it compares

| | `kubectl` alone | k9s / Lens | Argo Rollouts / Flagger | **RiskRoll Community** |
|---|---|---|---|---|
| Find unhealthy Deployments and Pods | Several commands, read by eye | Yes, interactive UI | Only for workloads they manage | **One command, one JSON report** |
| Explains why (deadline, crash loop, image pull, scheduling) | Spread across `describe` output | Yes, in the UI | Rollout analysis only | **Yes, per Deployment and Pod** |
| Rollback preview before changing anything | No | No | Not applicable | **Yes, server-side dry run** |
| Waits until the rollback is healthy | Separate `rollout status` | No | Yes | **Yes** |
| CI gate that fails on an unhealthy namespace | Write your own script | No | Yes, inside its own rollouts | **`--fail-on-unhealthy`** |
| Install in the cluster | No | No | Yes, a controller and CRDs | **No, uses your kubeconfig** |

RiskRoll Community does not replace a progressive-delivery controller: Argo Rollouts and Flagger run canaries and roll back automatically. It is a small, scriptable check and a safer manual rollback for any Deployment. Based on each project's public documentation; check their current docs for your setup.

## RiskRoll Enterprise

The Community edition covers health checks and manual rollback. **RiskRoll Enterprise** adds:

- **Risk-adaptive release decisions.** Each change is scored before it ships and released in full, as a canary, or held
- **Selective rollback.** After a failure, only the changed services on the degraded path are rolled back; healthy ones stay deployed
- **Dependency awareness** built from the calls your services actually make (OpenTelemetry)
- Evidence behind every decision, an audit journal, policies and commercial support

RiskRoll Enterprise implements German utility model DE 20 2026 106 958.2, *Computer system for risk-adaptive software deployment with automatic rollback*. To ask about Enterprise licences, pilots or OEM use, open an issue titled "Enterprise enquiry" or contact the author on [LinkedIn](https://www.linkedin.com/in/narayana-r-vemburaj-3972749/).

## Background

RiskRoll grew out of research on evidence-based automation in incident response:

- N. R. Vemburaj, *Evidence-Gated Autonomy: A Framework for Binding Autonomous Incident Response to Corroborated System Evidence*, IEEE Engineering, Technology & Innovation Conference (ETIC-2026), Los Angeles, December 2026.
- N. R. Vemburaj, *AI-Driven Incident Management: The Complete Framework for Intelligent Detection, Autonomous Response, and Organizational Learning at Scale*, SGSH Publications, 2026. ISBN 978-9366313702.

## Development

```bash
python3 -m unittest discover -s tests
```

Bug reports and pull requests are welcome. See [SECURITY.md](SECURITY.md) for reporting vulnerabilities.

## Licence

RiskRoll Community is free software under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only). For use that does not fit the AGPL, such as inside a closed-source product, a commercial licence is available. See [NOTICE](NOTICE).

Copyright 2026 Narayana R. Vemburaj.
