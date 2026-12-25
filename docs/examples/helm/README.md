# Helm delivery example

Copy the chart into a project's `deploy/helm` and adapt the example HTTP
service, container port, host, probes and replica counts to the application.
This example creates a Deployment and an internal Service. The URL is an
application setting. Configure routing and TLS separately.

Helm loads `values.yaml` automatically. Pass exactly one additional file.
Helm merges maps by key, so test changes only the log level and keeps the
shared format and time zone. The Deployment renders the reviewed `publicUrl`
expression with `tpl` after merging. Keep credentials and arbitrary user
expressions out of the values files.

| Environment | File | Default namespace | URL | Log level |
| --- | --- | --- | --- | --- |
| Test | `values-test.yaml` | `demo-test` | https://demo-test.example.org | debug |
| Production | `values-prod.yaml` | `demo` | https://demo.example.org | info |

Run this local check from the chart directory with Helm installed.

```sh
set -eu
image="zot.example.org/apps/demo@sha256:$(printf '%064d' 0)"
for env in test prod; do
  namespace=demo
  if [ "$env" = test ]; then namespace=demo-test; fi
  helm lint . --strict -f "values-$env.yaml" --set-string image="$image"
  helm template demo . -n "$namespace" -f "values-$env.yaml" --set-string image="$image"
done
if helm template demo . -f values-prod.yaml --set-string image=demo:latest >/dev/null 2>&1; then
  echo "Unexpectedly accepted a mutable image tag" >&2
  exit 1
fi
```

The check uses a placeholder digest. For a release, pass the actual image
reference from Zot. The caller must enforce authorization, select the values
file and pass the project namespace. An omitted environment means production
and requires a separate manual Action. The chart rejects missing profiles.
Promote the exact digest and chart revision verified in test.
