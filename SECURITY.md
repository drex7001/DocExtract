# Security policy

DocExtract handles business documents and the credentials of the systems around them. We take reports seriously and
thank everyone who reports responsibly.

## Reporting a vulnerability

**Please don't open a public issue.** Report privately through GitHub:
[Security → Report a vulnerability](https://github.com/drex7001/DocExtract/security/advisories/new) on this repository.

Include what you found, how to reproduce it (a minimal request or script), the version or commit, and the impact you
see. Please don't access other people's data, degrade the service, or test against DocExtract Cloud tenants that
aren't yours; a local instance (`docker compose up`) has everything.

## What to expect

| | Target |
|---|---|
| Acknowledgement | 3 business days |
| First assessment (severity, whether we can reproduce) | 10 business days |
| Fix for critical and high severity | 30 days, sooner when actively exploited |
| Fix for medium and low | the next minor release |

We keep you informed, credit you in the advisory if you wish, and publish a
[GitHub security advisory](https://github.com/drex7001/DocExtract/security/advisories) with the fixed versions once a
release is available. Please give us until then before disclosing.

## Supported versions

Security fixes go into the latest minor release (and the one before it for 3 months after a new minor). Upgrade
guide: [docs-site/upgrading.md](docs-site/upgrading.md).

## Scope

In scope: this repository's code (core and `ee/`), the Docker image, the Helm chart and the Compose files as shipped.
Out of scope: findings that need a compromised server or administrator account, missing hardening on a deployment
that ignores [docs-site/self-hosting.md](docs-site/self-hosting.md), rate-limit tuning, and reports from automated
scanners without a demonstrated impact.

The design's security measures (row-level security, envelope encryption, SSRF guards, signed URLs, SAML checks, supply
chain rules) are described in [ARCHITECTURE.md §17](ARCHITECTURE.md) and the guides in `docs-site/`.

*Placeholder terms — the response targets and safe-harbour wording require review before the first public release.*
