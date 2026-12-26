---
name: carlo-deploy
description: Prepare and validate Kubernetes Helm releases for the managed CARLO pipeline, including test and production values.
---

# Kubernetes delivery

When planning a Kubernetes release, preserve existing project conventions.
For new deployments use a versioned Helm chart in `deploy/helm`. Put shared
settings in `values.yaml` and only differences in `values-test.yaml` and
`values-prod.yaml`. Prefer named maps for shared variables. Derive fields
from the merged values in templates. Limit `tpl` to reviewed chart expressions
and keep credentials out of values. The managed release requires a root
Dockerfile and a Deployment named after the Helm release. Use the complete
`.Values.image` digest reference and the release namespace. Keep the chart
self-contained. Check both profiles with `helm lint` and
`helm template` using a placeholder image digest and no cluster credentials.

Document prerequisites, secrets, persistence, installation, upgrade and rollback.
Render and validate locally. Propose cluster commands for explicit approval.
Check context and namespace before applying. Verify restores before switching
traffic or starting a replacement service after a data migration. Verify rollout
and a functional service check before declaring the deployment complete.
