# Research Overview

This page is for researchers and faculty in software engineering, distributed systems and site
reliability engineering. It explains what RiskRoll Community does, which research it puts into
practice, what has and has not been tested, and where it could support further study.

**Contents:** [1. What it is](#1-what-it-is) ·
[2. Research context](#2-research-context) ·
[3. Design](#3-design) ·
[4. Relation to existing tools](#4-relation-to-existing-tools) ·
[5. Evidence and limitations](#5-evidence-and-limitations) ·
[6. Research and teaching opportunities](#6-research-and-teaching-opportunities) ·
[7. Reproducing the tests](#7-reproducing-the-tests) ·
[8. Citation and links](#8-citation-and-links)

---

## 1. What it is

| Item | Details |
|---|---|
| Name | RiskRoll Community |
| Purpose | Kubernetes Deployment health checks and safe manual rollback |
| Release | 0.2.1 (December 2026), [PyPI `riskroll`](https://pypi.org/project/riskroll/) |
| Size | About 900 lines of Python in [`riskroll/`](../riskroll/), no third-party dependencies |
| Licence | AGPL-3.0-only ([LICENSE](../LICENSE), [NOTICE](../NOTICE)) |
| Author | Narayana Rajasekhar Vemburaj |
| Status | Alpha. Unit and disposable-cluster tests only; no production evaluation |

It has two commands. `riskroll status` classifies each Deployment from a cluster read or a saved
JSON snapshot, and can act as a CI promotion gate. `riskroll rollback` restores a previous Pod
template through a preview, review, confirm and verify sequence.

## 2. Research context

RiskRoll is a small, concrete application of ideas from two pieces of the author's work:

- *Evidence-Gated Autonomy: A Framework for Binding Autonomous Incident Response to
  Corroborated System Evidence*, IEEE Engineering, Technology & Innovation Conference
  (ETIC-2026), Los Angeles, December 2026.
- *AI-Driven Incident Management* (SGSH Publications, 2026), in particular Chapter 4
  (evidence-gated autonomy, pp. 57–78), Chapter 5 (an approval bound to a snapshot and
  rechecked at execution, pp. 79–97) and Section 8.8 (mitigation is not recovery, p. 169). Its companion code and
  [academic overview](https://github.com/narayana006/ai-incident-management-companion/blob/main/docs/ACADEMIC-OVERVIEW.md)
  describe those frameworks in detail.

The shared principle is that an operational change should be allowed only on current,
consistent evidence, should apply exactly what a person reviewed, and should not be reported
as successful until the result is observed. RiskRoll applies that principle to one narrow
action: a manual Deployment rollback. It contains no AI model and makes no autonomous decisions.

## 3. Design

### Health classification

Each Deployment receives one state: `ready`, `progressing`, `degraded`, `paused`,
`scaled_down`, `terminating` or `unknown`. Missing, stale or contradictory controller
observations produce `unknown` rather than a guess. For example, a missing `spec.replicas`,
`Progressing=True` together with `ProgressDeadlineExceeded`, or an observed generation behind the
current generation all count as insufficient evidence ([`riskroll/status.py`](../riskroll/status.py)).

### Evidence-gated promotion

As a CI gate, `status` exits `0` (pass), `1` (failed gate) or `2` (input or operational error).
Incomplete input fails closed: empty or Pod-only reports, a continuation token, a positive
remaining item count or duplicate JSON keys all invalidate the input. Since 0.2.1, zero available
replicas with a positive goal fail `--fail-on-unhealthy` even during an initial rollout. The
report records the gate's options and the snapshot's SHA-256 digest, so a decision can be traced
to the evidence it used. The gate reads one snapshot; it cannot prove the snapshot is recent.

### Rollback bound to a reviewed plan

```mermaid
flowchart LR
    P["Preview<br/>(read, server dry run)"] --> R["Review<br/>(health, revisions, images, changed fields)"]
    R --> C["Confirm<br/>(--execute --confirm PREVIEW_ID)"]
    C --> W["Conditional write<br/>(UID, generation, resource version)"]
    W --> V["Verify<br/>(revision, template, ready replicas)"]
    C -. "plan or health changed" .-> X["Refuse; preview again"]
```

- **Preview.** RiskRoll selects ReplicaSets owned by the Deployment's UID, resolves the target
  revision and validates the proposed template with a server-side dry run. It refuses paused,
  terminating and zero-replica Deployments, and refuses when health evidence is missing, stale or
  contradictory.
- **Binding.** The preview ID is a SHA-256 fingerprint of the reviewed plan: source, health,
  reviewed metadata, UID, generation, source and target revisions, and the current and target
  templates ([`riskroll/rollback.py`](../riskroll/rollback.py)). Execution recomputes it and
  refuses on any mismatch, so a change in health or configuration invalidates the old preview.
  This mirrors the book's Chapter 5 idea of an approval that expires when the material evidence
  changes.
- **Healthy-workload guard.** Rolling back a `ready` Deployment requires an explicit
  `--allow-healthy`. That flag cannot override stale evidence or a mismatched preview.
- **Conditional write.** The patch tests the Deployment's UID, generation and resource version
  in the write itself, so a concurrent change causes a refusal rather than an overwrite.
- **Verification.** RiskRoll polls for up to two minutes for the restored template, the expected
  new revision, controller observation and ready replicas. It follows autoscaler changes, and
  reports `drift` or `superseded` when a separate change is observed, instead of claiming
  success. An acknowledged write with an unverified rollout is reported as such.

Only the Pod template is restored. Database migrations, external configuration and other release
side effects are outside its scope and need separate recovery.

## 4. Relation to existing tools

| Tool | What it does | Difference |
|---|---|---|
| `kubectl rollout undo` | Restores a previous revision; supports a dry run | RiskRoll adds a health precondition, a plan-bound confirmation, a conditional write and post-write verification in one JSON workflow |
| Argo Rollouts, Flagger | Progressive delivery with automated analysis and abort | They automate canary and blue-green releases; RiskRoll Community is a manual tool with no controller in the cluster |
| `kubectl rollout status` | Waits for a rollout to finish | RiskRoll classifies every Deployment in a snapshot and fails closed on incomplete evidence |

These are differences in scope and workflow, not claims of superior performance. No comparative
evaluation has been done.

**RiskRoll Enterprise** is a separate, closed-source edition that adds risk-scored release
decisions and selective rollback. It implements German utility model DE 20 2026 106 958.2,
*Computer system for risk-adaptive software deployment with automatic rollback*. Its internals
are not part of this repository and are not described here.

## 5. Evidence and limitations

| Evidence | What it shows | What it does not show |
|---|---|---|
| 49 unit tests ([`tests/`](../tests/)) | Classification, gate, input validation and rollback logic on constructed inputs | Behaviour against real cluster timing or controllers |
| Disposable-cluster test ([`scripts/kind_smoke.py`](../scripts/kind_smoke.py)) | A script that creates a temporary kind cluster and exercises rollback, repeated scaling, metadata changes and an overlapping deployment, then deletes the cluster | Results across Kubernetes versions, cluster sizes or production workloads. Run outputs are not recorded in this repository |
| Sample snapshot ([`examples/`](../examples/)) | A constructed degraded Deployment for trying the tool without a cluster | Real incident data |

There are no production deployments, user studies, adoption figures or measured effects on
recovery time. A failed health check is not, by itself, sufficient evidence for an automatic
rollback, and the tool does not attempt one.

## 6. Research and teaching opportunities

- **Evidence sufficiency for gates.** Which controller signals, and how fresh, are needed before
  a promotion gate can be trusted? The gate's fail-closed rules are a concrete starting point.
- **Time-of-check to time-of-use in operations.** Compare plan-bound confirmation and
  conditional writes with plain `rollout undo` under injected concurrent changes.
- **Verification semantics.** When is a rollback "done"? Study the `unverified`, `drift` and
  `superseded` outcomes against real rollouts and autoscaler activity.
- **Human review.** Does a preview with changed fields and health evidence change what operators
  approve? A small user study could compare it with a bare command.
- **Teaching.** At under a thousand lines with no dependencies, the code is small enough to read
  in a class on Kubernetes control loops, safe automation or defensive tool design.

## 7. Reproducing the tests

```bash
git clone https://github.com/narayana006/riskroll-community.git
cd riskroll-community
python3 -m unittest discover -s tests          # 49 tests, no cluster needed
python3 -m riskroll status --file examples/deployments-and-pods.json --include-pods
```

The optional disposable-cluster test needs Docker, kind and kubectl. It uses a separate
kubeconfig and deletes its cluster afterwards:

```bash
docker pull nginx:stable-alpine
python3 scripts/kind_smoke.py
```

## 8. Citation and links

Citation metadata is in [CITATION.cff](../CITATION.cff) (GitHub's **Cite this repository**
button uses it).

```bibtex
@software{vemburaj2026riskroll,
  author  = {Vemburaj, Narayana Rajasekhar},
  title   = {RiskRoll Community: Kubernetes Deployment health checks and safe manual rollback},
  version = {0.2.1},
  year    = {2026},
  url     = {https://github.com/narayana006/riskroll-community}
}
```

- Package: [pypi.org/project/riskroll](https://pypi.org/project/riskroll/)
- Website: [riskroll-site.vercel.app](https://riskroll-site.vercel.app)
- Book companion: [ai-incident-management-companion](https://github.com/narayana006/ai-incident-management-companion)
- Author: [Google Scholar](https://scholar.google.com/citations?user=awvsPVAAAAAJ) ·
  [LinkedIn](https://www.linkedin.com/in/narayana-r-vemburaj-3972749)
