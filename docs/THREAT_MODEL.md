# Threat model

This document covers what Reelhouse protects, who it trusts, and what it does not defend against. Report anything that breaks these assumptions privately, using the [security policy](https://github.com/ohallord/reelhouse/security/policy).

## What it protects

- **Accounts and sessions.** User passwords, passkeys, and session cookies.
- **Integration credentials.** Radarr, Sonarr, SABnzbd, TMDb, Fanart.tv, Syncthing, Plex, Emby, Jellyfin, and SMTP URLs and API keys. They are stored encrypted in the `IntegrationConfig` table.
- **The media library.** The mover and the cleanup wizard can move and delete files. The transcoder can replace originals.
- **Request history and logs.** These show who asked for what.

## Who is trusted

| Actor | Trust |
| --- | --- |
| Admin | Full control: integrations, users, logs, scans, deletions. Holds every permission. |
| Logged-in user | Browses the library and discovery pages and requests titles. By default any logged-in user can add a title to Radarr or Sonarr without approval (existing users keep add plus auto-approve). An admin can remove auto-approve per user so requests wait for approval, and can set request quotas. |
| Anonymous visitor | Reaches only the login, 2FA, and password-recovery endpoints. Every integration route needs a session. |
| Integrated services | Trusted to return well-formed data, but their text is escaped before it reaches the page. |
| Host operator | Has the `.env` file, the database, and the media mounts. Out of scope. |

## Controls

- **Fail-closed bootstrap.** There is no default password. The first admin exists only when `INITIAL_ADMIN_PASSWORD` is set. That admin must change the password at first login.
- **Sessions.** JWT cookies are `HttpOnly`, `SameSite=Lax`, and `Secure` over HTTPS. Each password change revokes older tokens. Disabled users' tokens are ignored.
- **One-time codes.** 2FA and recovery codes come from `secrets`, are compared in constant time, expire after 10 minutes, lock out after 5 wrong guesses, and are rate-limited per user, and are stored in the database as hashes (never the code or token itself). Password recovery returns the same response, with the same minimum response time and no database writes, for unknown users; forgot-password and code verification also have per-process flood limits.
- **Authenticator app (TOTP).** The secret is stored Fernet-encrypted under a key derived from `JWT_SECRET` (a leaked database alone does not reveal it), codes are checked in constant time over +-1 step and cannot be replayed (last accepted step is stored), recovery codes are stored as HMACs and work once, and wrong codes are rate-limited per pod and locked per user across replicas. Disabling it needs the password and a code. Enrolling revokes older sessions, the admin policy is enforced server-side, and an unusable key fails closed (503) instead of counting wrong codes; losing `JWT_SECRET` needs `main.py totp-reset`.
- **Sign in with Plex.** The PIN is bound to the starting browser by an encrypted (Fernet) HttpOnly cookie, so knowing a pin id is not enough to collect a session; the start and poll routes are unauthenticated and rate limited per IP and per PIN. The user's plex.tv token is read once, sent only in a header, never stored, logged or returned, and the PIN is deleted afterwards. Identity is Plex's numeric account id (unique with the provider), never a username, so renaming or taking over a username grants nothing. Access also needs the account to list the configured server's `machineIdentifier`. Default is link-only; auto-create makes a `user` with the default request permissions and no password. Plex sign-in always applies the user's own second factor (TOTP or emailed code) exactly as a password login does; `require_totp_for_external` additionally refuses Plex sign-in for users who have no second factor; admin accounts still obey `require_totp_for_admins`. Unlinking needs the password and signs other sessions out. The HTTP client's request log lines are suppressed (`httpx`/`httpcore` at WARNING), so the PIN code never reaches console, log file or the admin log stream. Residual: anyone who controls a linked Plex account can sign in as the linked user.
- **Authorization.** Admin actions depend on `get_admin_user`. Other gated actions use per-user permission bits read from the database on every request (the JWT carries none, so forged claims grant nothing). Editing permissions: no self-edit, only bits you hold, `ADMIN` and `MANAGE_USERS` admin-only. `/add` only accepts root folders that Radarr or Sonarr already list.
- **Output escaping.** Untrusted text goes through `escapeHtml` before it reaches `innerHTML`. Search's empty-results line escapes the query the same way.
- **Local image paths.** `/serve-local-art` and a local `/imgproxy` URL open a file only after `realpath` shows it is inside a configured media or source directory. The path that is opened is that real path. The SMTP connection test returns a fixed error string; the exception stays in the server log.
- **Supply chain.** CI runs tests, a coverage gate, a dependency license check, and an SBOM build on every pull request. Dependabot, CodeQL, and secret scanning with push protection run on GitHub.

## Not defended against

- A portal exposed to the internet without TLS. Put it behind HTTPS. See [docs/INSTALL.md](INSTALL.md) for the Helm ingress TLS settings.
- Someone with shell access to the host, the database file, or `.env`.
- A compromised Radarr, Sonarr, or media server account. Reelhouse acts on what those services report.
- Pending one-time codes are held in memory, so a restart cancels them. That is by design, not a vulnerability.

## Incident response

1. **Receive.** Reports arrive through GitHub private vulnerability reporting. Acknowledge within the time in the security policy.
2. **Assess.** Reproduce the report, confirm the affected versions, and rate its severity in a private security advisory.
3. **Fix.** Develop the fix privately, out of public branches and issues. Add a test that fails without the fix.
4. **Release.** Ship a patched release, publish the advisory with a CVE if one applies, and credit the reporter unless they ask not to be named.
5. **Contain.** If a credential leaked, rotate it first, then remove it from the source.
6. **Review.** Update this document if the incident exposed a wrong assumption.
