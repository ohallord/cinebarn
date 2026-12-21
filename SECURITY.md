# Security policy

Cinebarn holds user accounts, passkeys, two-factor secrets and credentials for the media servers it manages. We take vulnerability reports seriously.

## Reporting a vulnerability

**Please do not open a public issue.** Report privately with GitHub's [private vulnerability reporting](https://github.com/ohallord/cinebarn/security/advisories/new) (**Security → Report a vulnerability** on the repository), or email [security@cinebarn.io](mailto:security@cinebarn.io).

Please include:

- the affected component (web app, API, transcoder, installer, Helm chart) and the version or commit;
- steps to reproduce, or a proof of concept;
- the impact as you understand it.

What to expect:

- acknowledgement within **5 business days**;
- an initial assessment and severity within **14 days**;
- a fix or mitigation plan, with credit in the advisory unless you prefer to stay anonymous.

Please give us a reasonable chance to fix the issue before you disclose it publicly.

## Supported versions

Security fixes go to the latest release and the `main` branch only.

## Scope

In scope: the Python backend (`media_manager/`), the web interface (`media_manager/web/`), the transcoder, the install and setup scripts, and the Helm chart in `k8s/helm/`.

Out of scope:

- deployments that ignore the hardening guidance in [the install guide](docs/INSTALL.md), for example an exposed instance with default settings;
- vulnerabilities in third-party services Cinebarn integrates with, such as Plex, Jellyfin, Sonarr or Radarr.
