# Helm chart

`deploy/helm/docextract` runs DocExtract on Kubernetes (ARCHITECTURE.md §3.2): an `api` Deployment (HPA on CPU),
`worker` (optionally scaled on queue depth by KEDA's PostgreSQL scaler), a single `scheduler`, an Ingress, a
PodDisruptionBudget and a Prometheus PodMonitor. The API pods migrate the database in an init container before they
start (concurrent pods take turns on an advisory lock); workers and the scheduler wait for it.

```sh
helm install docextract deploy/helm/docextract -f my-values.yaml
```

Read `docs-site/self-hosting.md` → Kubernetes for the values, secrets and an example. Checks: `helm lint` and
kubeconform on `ci/*-values.yaml`, and `scripts/smoke-helm.sh` (a kind cluster: install, roll out, `/readyz`, doctor,
upgrade) — both run in CI (job `helm`).
