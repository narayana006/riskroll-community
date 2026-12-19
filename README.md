# RiskRoll Community

[![PyPI](https://img.shields.io/pypi/v/riskroll)](https://pypi.org/project/riskroll/)
[![Python](https://img.shields.io/pypi/pyversions/riskroll)](https://pypi.org/project/riskroll/)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue)](https://github.com/narayana006/riskroll-community/blob/main/LICENSE)
[![Website](https://img.shields.io/badge/website-riskroll--site.vercel.app-34d399)](https://riskroll-site.vercel.app)

[![RiskRoll Community in 60 seconds: find what's broken, preview a rollback, roll back safely, and gate CI](https://raw.githubusercontent.com/narayana006/riskroll-community/main/docs/demo.gif)](https://riskroll-site.vercel.app/#community)

[Watch the narrated overview](https://riskroll-site.vercel.app/#community) · The video shows 0.1.0. Rollback in 0.2.0 adds a confirmation step, described below.

**See which Kubernetes Deployments are unhealthy and why, and roll one back safely, from one small command-line tool.**

RiskRoll Community reads your Deployments and Pods and reports plainly what is wrong: missed progress deadlines, crash loops, image-pull errors and Pods that cannot be scheduled. When you need to undo a release, `riskroll rollback` shows you what will happen first and requires both `--execute` and the preview ID to make a change.

- Python 3.11 or later, **no third-party dependencies**
- Uses your existing `kubectl`, kubeconfig and permissions
- **Read-only by default.** Nothing in the cluster changes unless you ask
- JSON output that works in scripts and CI pipelines

## Install

```bash
python -m pip install riskroll
riskroll --version
```

Requires Python 3.11 or later. Already installed? Run `python -m pip install --upgrade riskroll`. See [what's new in 0.2.1](#whats-new-in-021).

## Try it without a cluster

[Download the sample snapshot](https://raw.githubusercontent.com/narayana006/riskroll-community/main/examples/deployments-and-pods.json) (or use `examples/deployments-and-pods.json` in a clone) and run:

```bash
riskroll status --file deployments-and-pods.json --include-pods
```

RiskRoll reports the Deployment `web` as `degraded` (`ProgressDeadlineExceeded`) and its Pod waiting in `CrashLoopBackOff` after 7 restarts.

**Why is the Pod Running while the rollout has failed?** The sample Deployment has one available replica out of two and exceeded its progress deadline. Its Pod reports the Running phase while the app container waits in `CrashLoopBackOff` after seven restarts. When Kubernetes reports a previous termination, `previous_termination` shows its reason and exit code separately from the current container state. Pod diagnostics help you investigate. They do not establish cause.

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
| `degraded` | Kubernetes reports a missed deadline, replica failure, or loss of minimum availability after rollout completion |
| `paused` | The rollout was paused without an outstanding failure |
| `scaled_down` | Zero replicas are requested |
| `terminating` | The Deployment is being deleted |
| `unknown` | The controller observation is stale, incomplete or contradictory |

### Use it as a CI gate

**For promotion, use `--expect` with a fresh observation of the intended workload.** Supply its namespace and name. This checks readiness in the supplied observation. It cannot prove the snapshot is recent or identify a specific release. Repeat `--expect` for additional workloads.

```bash
riskroll status --kubeconfig ~/.kube/config --context my-context --namespace my-app --expect my-app/web
```

| Option | Pass condition |
|---|---|
| No gate | Valid input. Reports health without stopping the pipeline. |
| `--expect namespace/name` | Every named Deployment is present and ready. Other workloads are ignored unless another gate is set. |
| `--require-ready` | At least one Deployment exists and every Deployment is ready. |
| `--fail-on-unhealthy` | At least one Deployment exists, none is degraded or unknown, and each positive replica target has at least one available replica. Progressing, paused, terminating and scaled-down states can still pass. |

All selected gates must pass. In 0.2.0, **empty and Pod-only reports fail every gate**. Pod diagnostics alone do not decide Deployment readiness. A nonempty continuation token, a positive remaining item count or duplicate JSON keys invalidate the input. Conflicting replica observations cannot establish readiness. The check reads one snapshot. It does not wait for an ongoing release.

Exit code `0` means success, `1` means a failed gate and `2` means an input or operational error. A failed gate still prints the report with `gate.failures`.

**Startup behavior changed in 0.2.1.** Even during an initial rollout, zero available replicas with a positive goal fails `--fail-on-unhealthy`. This applies when progress deadlines are disabled or `maxUnavailable` permits zero serving replicas. A temporarily unavailable workload can recover. A failed check alone is insufficient evidence for an automatic rollback.

Each gate records its options in `gate.policy`. Deployment rows include `uid` and `resource_version` when supplied. A missing `spec.replicas` yields a null desired count and `unknown`. Supply an actual controller observation with the desired count and an Available condition for positive goals. Known contradictions, such as Progressing=True paired with ProgressDeadlineExceeded, block promotion and rollback.

### Review offline

Save a snapshot and inspect it locally only if the export succeeds. Keep real cluster exports private. Use UTF-8 or UTF-16 with a byte order mark. The report records the exact file digest in `source.sha256`.

```bash
snapshot=$(mktemp) &&
  kubectl --context my-context --namespace my-app get deployments.apps,pods -o json > "$snapshot" &&
  riskroll status --file "$snapshot" --include-pods
```

## Roll back a Deployment

**Preview → review → confirm → verify**

1. Preview the previous retained revision. Add `--to-revision N` to choose one explicitly. RiskRoll lists ReplicaSets in the namespace and selects those controlled by the Deployment UID. It validates the proposed template with a server dry run and rejects unexpected metadata changes.

```bash
riskroll rollback web --kubeconfig ~/.kube/config --context my-context --namespace my-app
```

2. Review `source_health` for current conditions and replica counts. Missing, stale or contradictory health evidence stops the rollback. Check `from_revision`, `to_revision`, `changed_fields` and the current and target images and template hashes. Raw environment values are omitted. A matching template returns `rollout: skipped` and `changed: false` without patching. Paused, terminating and zero-replica Deployments are refused.

3. To apply, repeat the same command with both flags below. Replace `PREVIEW_ID` with the returned `preview_id`. Keep any original `--to-revision` option. **Health changes invalidate the old preview.** If a fresh preview shows `ready`, add `--allow-healthy` to the execution command only when you deliberately want to undo a healthy release. It cannot override stale evidence or a mismatched preview. Spell out all long options.

```bash
riskroll rollback web --kubeconfig ~/.kube/config --context my-context --namespace my-app --execute --confirm PREVIEW_ID
```

4. RiskRoll rechecks the plan and tests the UID, generation and resource version in the write itself. It polls for up to two minutes for the restored template, the expected new revision, controller observation and ready replicas. Restoring revision 1 from revision 2 normally produces revision 3. If an autoscaler changes the replica count during verification, RiskRoll checks the new target and reports `scaled`, the latest `desired_replicas` and the observed sequence in `replica_goals`. A temporary capacity shortfall or an inherited failure can clear within the same two-minute window. RiskRoll only polls during this wait. A new explicit controller failure stops verification. Scaling to zero records the zero target and stops with an unverified result. Unrelated changes to Deployment labels or annotations stop verification with `drift`. Check application health separately.

### If execution stops

Rollback reports use JSON schema version 2. Capture stdout even on exit 2. Argument parsing errors go to stderr.

| Result | What to do |
|---|---|
| `write: not_attempted` | No persistent write was attempted. Resolve the error and preview again. |
| `write: unknown` or `changed: null` | Inspect the live Deployment and history before any retry. The change may have taken effect. |
| `write: acknowledged`, `rollout: unverified` or `degraded` | Check the reported phase and the live rollout. Never blindly repeat an undo. |
| `rollout: drift` | A separate configuration change prevents verification. Inspect the current Deployment. |
| `rollout: superseded` | A competing change was observed. Review the new deployment with its owner. |

Only the Pod template is restored. Database migrations, external configuration and release side effects require separate recovery steps. A preview ID identifies the reviewed plan. Kubernetes permissions still govern access.

## What's new in 0.2.1

- Stricter checks for missing replica targets, conflicting conditions, and zero availability. Review the [CI gate behavior](#use-it-as-a-ci-gate) before upgrading.
- Rollback verification allows time for transient conditions to clear and reports a scale-down to zero accurately.
- Status JSON includes gate configuration, snapshot identity and the previous container exit when available. Existing JSON fields retain their names.
- Repeated single-value options such as `--file`, `--context` and `--confirm` now produce an argument error. Repeat `--expect` to select several workloads.

## What's new in 0.2.0

- **Confirmed rollback.** `--execute` now also needs `--confirm PREVIEW_ID` from a fresh preview, so you apply exactly the plan you reviewed.
- **Healthy-workload guard.** Rolling back a `ready` Deployment needs `--allow-healthy`. Stale, missing or contradictory health evidence stops the rollback.
- **Safer writes and verification.** The write is tied to the Deployment's UID, generation and resource version. Verification follows autoscaler changes, detects drift and reports competing releases instead of overwriting them.
- **Stricter CI gates.** New `--expect namespace/name` and `--require-ready` gates. Empty, Pod-only or partial inputs fail every gate. Exit codes are `0` pass, `1` failed gate, `2` error.
- **More accurate states.** A paused rollout, a missed deadline after a pause and a loss of availability after completion are each classified correctly.
- Rollback JSON uses schema version 2. Full details are in the [release notes](https://github.com/narayana006/riskroll-community/releases/tag/v0.2.0).

## Permissions

| Command | Namespace permissions |
|---|---|
| `status` | List Deployments and optionally Pods |
| `rollback` preview and execution | Get and patch Deployments, list ReplicaSets. The server dry run needs patch permission. |

RiskRoll uses the selected kubeconfig and context. No in-cluster controller is required. [kubectl can also dry-run an undo](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_rollout/kubectl_rollout_undo/). RiskRoll combines the revision history, template summary, confirmation and verification in a JSON workflow. Argo Rollouts and Flagger support progressive delivery. Community handles manual rollback.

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

## For researchers and faculty

RiskRoll Community is a small, readable implementation of evidence-gated change: act only on current, consistent health evidence, apply exactly the reviewed plan, and verify the result. The [Research Overview](https://github.com/narayana006/riskroll-community/blob/main/docs/RESEARCH-OVERVIEW.md) explains the design, its relation to the ETIC-2026 paper and the book, what has and has not been tested, and open research questions. Citation details are in [CITATION.cff](https://github.com/narayana006/riskroll-community/blob/main/CITATION.cff).

## Development

```bash
python3 -m unittest discover -s tests
```

For an optional integration test, start Docker and install kind and kubectl. The script creates a disposable cluster with a separate kubeconfig, tests rollback, repeated scaling, metadata changes and an overlapping deployment, and deletes that cluster. Run from the repo root.

```bash
docker pull nginx:stable-alpine
python3 scripts/kind_smoke.py
```

Bug reports and pull requests are welcome. See [SECURITY.md](https://github.com/narayana006/riskroll-community/blob/main/SECURITY.md) for reporting vulnerabilities.

## Licence

RiskRoll Community is free software under the [GNU Affero General Public License v3.0](https://github.com/narayana006/riskroll-community/blob/main/LICENSE) (AGPL-3.0-only). For use that does not fit the AGPL, such as inside a closed-source product, a commercial licence is available. See [NOTICE](https://github.com/narayana006/riskroll-community/blob/main/NOTICE).

Copyright 2026 Narayana R. Vemburaj.
