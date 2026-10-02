# Editions and licences

| | Community | Enterprise (self-hosted) | Cloud |
|---|---|---|---|
| Licence | AGPL-3.0 | AGPL core + commercial `ee/` licence ([LICENSE-EE](../LICENSE-EE)) | hosted |
| Pipeline, templates, review, API, webhooks, analytics | ✓ | ✓ | ✓ |
| Organizations, roles, OIDC sign-in, 2FA (and requiring it) | ✓ | ✓ | ✓ |
| Every storage backend and LLM provider; an organization's own bucket and LLM keys | ✓ | ✓ | by plan |
| [SAML single sign-on](sso.md), [SCIM](scim.md), audit-log export, custom roles | — | ✓ (what the licence lists) | Enterprise plan |

The default Docker image contains the Enterprise plugins; without a licence they stay off and the instance is the
community edition. `--build-arg EDITION=community` builds an image without them.

## Activating a licence

```sh
DOCEXTRACT_LICENSE_KEY=dxl1.eyJ…    # deploy/.env, or the Kubernetes secret
```

Restart. `docextract doctor` shows the licence (`licence: Enterprise licence for Acme (12/50 seats, until …)`), the
operator console shows the edition, seats and expiry, and the API logs a warning at startup when the key is rejected.

The key is checked offline — an Ed25519 signature over the licence's terms (licensee, seats, features, expiry) — so
nothing calls home and air-gapped installs work.

## Seats and expiry

- **Seats** are users who belong to at least one organization. Going over the licence's count only warns (doctor, the
  operator console); nothing is blocked. Talk to us about more seats.
- **Expiry**: from 30 days before, doctor warns. After it, a **14-day grace period** keeps everything on with warnings;
  then the Enterprise features switch off: SAML sign-in and SCIM stop, audit export and creating or editing custom
  roles are refused. Nothing is deleted: members keep their custom roles, settings stay as they were, and a renewed key
  turns it all back on at the next restart.

## For maintainers: issuing licences

The signing key never enters the repository. With `ee/` installed:

```sh
uv run python -m docextract_ee.licensing keygen --out ~/.config/docextract/licence-signing   # once; add the printed
                                                                                              # line to licensing/keys.py
uv run python -m docextract_ee.licensing issue --key ~/.config/docextract/licence-signing/<kid>.pem \
  --licensee "Acme Corp" --seats 50 --expires 2027-10-31          # --feature sso --feature scim … (default: all)
uv run python -m docextract_ee.licensing inspect dxl1.…           # decode, and check against this build's keys
```

Rotate by adding a new public key to `ee/src/docextract_ee/licensing/keys.py`, issuing new licences with it and
removing the old key once every licence it signed has expired.
