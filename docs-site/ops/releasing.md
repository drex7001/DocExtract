# Releasing

Semantic versions (ARCHITECTURE.md §19): `MAJOR.MINOR.PATCH`, pre-releases `1.2.0-rc.1`. Migrations are forward-only;
every minor version gets upgrade notes in [upgrading.md](../upgrading.md). The workflow is
[`.github/workflows/release.yml`](../../.github/workflows/release.yml); a tag starts it.

## Cut a release

```sh
git switch master && git pull
uv run python scripts/release_version.py bump 1.2.0   # backend, ee, __version__, frontend, Helm chart; dates the changelog
uv lock                                               # the workspace packages' versions
$EDITOR CHANGELOG.md docs-site/upgrading.md           # the [1.2.0] section; upgrade notes for a new minor
git commit -am "chore: release 1.2.0" && git push     # through a pull request, like every change
git tag -s v1.2.0 -m "DocExtract 1.2.0" && git push origin v1.2.0
```

The workflow then:

1. **prepare** — `release_version.py check` (every version field and a `## [1.2.0]` changelog section), drafts the
   GitHub release from the changelog.
2. **image** (full and community editions, in parallel) — builds `linux/amd64` + `linux/arm64`, pushes **by digest**
   with BuildKit's SBOM and SLSA provenance (`mode=max`), scans both platforms with Trivy (**fixable HIGH/CRITICAL stop
   the release** before anything is tagged), signs the digest with cosign (keyless: the workflow's GitHub identity,
   recorded in the public Rekor log), attests an SPDX SBOM (syft), then tags `1.2.0`, `1.2` and `latest` (not for
   pre-releases) and attaches the SBOM to the release.
   - `ghcr.io/drex7001/docextract` — the full image (`ee/` included, activated only by cloud mode or a licence, D-018)
   - `ghcr.io/drex7001/docextract-community` — `ee/` stripped (pure AGPL-3.0)
3. **chart** — packages `deploy/helm/docextract` at the release version, pushes it to `oci://ghcr.io/drex7001/charts`,
   signs it, attaches the `.tgz`.
4. **publish** — the draft becomes the release.

A failed run can be repeated for the same tag (Actions → Release → *Run workflow* with the tag): pushes by digest are
idempotent, signatures are added again, the release is re-drafted and published at the end.

**First release only**: GHCR creates new packages as *private*. Make `docextract`, `docextract-community` and
`charts/docextract` public (package settings → visibility), and link them to the repository.

## Verify what you install

```sh
# the image: signed by this repository's release workflow, from a v* tag
cosign verify ghcr.io/drex7001/docextract:1.2.0 \
  --certificate-identity-regexp '^https://github.com/drex7001/DocExtract/.github/workflows/release.yml@refs/tags/v' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

# its SBOM (SPDX), attested by the same identity
cosign verify-attestation --type spdxjson ghcr.io/drex7001/docextract:1.2.0 \
  --certificate-identity-regexp '^https://github.com/drex7001/DocExtract/.github/workflows/release.yml@refs/tags/v' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com | jq -r .payload | base64 -d | jq .predicate.name

# BuildKit's SBOM and provenance
docker buildx imagetools inspect ghcr.io/drex7001/docextract:1.2.0 --format '{{ json .Provenance }}'

# the chart
cosign verify ghcr.io/drex7001/charts/docextract:1.2.0 \
  --certificate-identity-regexp '^https://github.com/drex7001/DocExtract/.github/workflows/release.yml@refs/tags/v' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
helm install docextract oci://ghcr.io/drex7001/charts/docextract --version 1.2.0 -f values.yaml
```

Pin images by digest in production (`image.tag: 1.2.0@sha256:…` in Helm, `image = "…@sha256:…"` in Terraform). A
Kubernetes admission policy (Sigstore policy-controller, Kyverno) can require the signature above.

## Roll back

- **Helm**: `helm rollback <release>`. **ECS**: the service's previous task definition revision (the deployment circuit
  breaker rolls back failed deployments by itself). **Compose**: the previous image tag.
- Migrations are forward-only: an older image runs against the newer schema only within the same minor version
  (additive changes). Across minors, restore from backup instead ([backup-restore.md](backup-restore.md)) — the upgrade
  notes say when a migration isn't backward-compatible.

## Pull requests already rehearse it

CI builds the image, scans it with Trivy, generates the SPDX SBOM with syft, lints the chart (kubeconform with CRD
schemas) and installs it on kind, and lints the workflows (actionlint). The multi-arch build, signing, attestation,
chart push and verification were rehearsed against a local registry with a throwaway key on 2026-10-02 (cosign's
keyless signing only works inside GitHub Actions).
