#!/usr/bin/env bash
# The Helm chart on a throwaway kind cluster: builds the image, loads it, starts a PostgreSQL with the production role
# split, installs the chart (two API pods migrating concurrently under the advisory lock, a worker, the scheduler),
# waits for every rollout and checks /readyz and doctor through the cluster. Needs docker, kind, helm and kubectl.
#   bash scripts/smoke-helm.sh            # KEEP_CLUSTER=1 to leave the cluster running afterwards
set -euo pipefail
cd "$(dirname "$0")/.."
cluster="${KIND_CLUSTER:-docextract-helm-smoke}"
chart=deploy/helm/docextract
image=docextract:helm-smoke
export KUBECONFIG="${KUBECONFIG_SMOKE:-$(mktemp)}"

cleanup() {
  kubectl get pods -o wide || true
  kubectl logs deploy/dx-docextract-api --all-containers --tail 30 2>/dev/null || true
  if [ -z "${KEEP_CLUSTER:-}" ]; then kind delete cluster --name "$cluster" >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

kind create cluster --name "$cluster" --wait 120s
docker build -t "$image" --build-arg "APT_CHECK_DATE=${DOCEXTRACT_APT_CHECK_DATE:-true}" .
kind load docker-image "$image" --name "$cluster"

kubectl create configmap smoke-postgres-init --from-file=deploy/postgres/init/01-roles.sh
kubectl apply -f "$chart/ci/postgres.yaml"
kubectl rollout status deploy/postgres --timeout 180s

helm install dx "$chart" -f "$chart/ci/smoke-values.yaml" --wait --timeout 10m
for role in api worker scheduler; do
  kubectl rollout status "deploy/dx-docextract-$role" --timeout 300s
done

kubectl port-forward svc/dx-docextract 18080:80 >/dev/null 2>&1 &
forward=$!
for _ in $(seq 1 30); do curl -sf http://127.0.0.1:18080/healthz >/dev/null && break; sleep 1; done
curl -sf http://127.0.0.1:18080/readyz | grep -q '"database":"ok"'
curl -sf http://127.0.0.1:18080/api/internal/meta | grep -q '"name":"DocExtract"'
kill "$forward"
kubectl exec deploy/dx-docextract-api -c api -- docextract migrate --check
kubectl exec deploy/dx-docextract-api -c api -- docextract doctor --json | python3 -c '
import json, sys
checks = {c["name"]: c["status"] for c in json.load(sys.stdin)}
for name in ("database.app", "database.admin", "migrations", "rls.app_role", "storage"):
    assert checks.get(name) == "ok", (name, checks.get(name))
print("doctor:", ", ".join(f"{k}={v}" for k, v in sorted(checks.items())))'

# An upgrade rolls the pods (the API pods migrate first, again a no-op).
helm upgrade dx "$chart" -f "$chart/ci/smoke-values.yaml" --set config.logLevel=DEBUG --wait --timeout 10m
kubectl rollout status deploy/dx-docextract-api --timeout 300s

trap - EXIT
if [ -z "${KEEP_CLUSTER:-}" ]; then kind delete cluster --name "$cluster" >/dev/null; fi
echo "helm smoke test passed"
