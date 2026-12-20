# Security model

## Scope

The CLI reads configured blocklists, validates and caches them, and
synchronizes rules into selected Control D profiles. `gh_client.py` reads
upstream data. `api_client.py` handles Control D requests. Rules and cached
metadata cross the upstream data boundary.

## Assets and trust boundaries

Protect the Control D API credential, DNS rule integrity, cache contents, and
repository and CI access. Upstream blocklist publishers, dependency suppliers,
and GitHub contributors are relevant threat sources.

## Security invariants

Use these requirements when reviewing changes.

- Blocklist data must pass URL and schema validation before it can influence a
  Control D update. Validate cached data at use.
- Keep Control D credentials scoped to `api.controld.com` and redact
  credentials from diagnostics.

## GitHub Actions

GitHub Actions is a separate trust boundary. Assume contributors can control
pull request content and any comments or issue text they can submit. Authorize
the actor and verify the source revision before a job can access secrets,
write to a repository, or publish a release. Use scoped, step-local
credentials and reviewed action versions pinned to commit SHAs. Treat PR and
issue content as data when passing it to shells or AI tools.

## Observed controls

The default blocklist hosts and the `allowed_blocklist_domains` override are
documented in `SECURITY.md`. Both the upstream client in `gh_client.py` and
the Control D client in `sync/client.py` explicitly disable redirects.

## Security reporting

Follow the [security policy](SECURITY.md) to report vulnerabilities.
