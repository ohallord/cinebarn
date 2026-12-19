---
title: Users and security
description: Manage Media Manager accounts, passkeys and 2FA, understand the fail-closed bootstrap, and put the portal behind HTTPS.
---

# Users and security

## Accounts

**Admin → Users** creates accounts, shows last-login times, forces a password reset, and disables accounts. Roles are admin and user. Admin actions need the admin role.

Sign-in supports passwords, WebAuthn passkeys and 2FA. After an admin changes a password, that user must set a new one. Changing a password signs out every other session. Disabled accounts cannot sign in.

## Recovery codes

Forgot Password and 2FA use one-time codes sent by email or SMS. Codes expire after 10 minutes and lock after 5 wrong guesses. Pending codes are held in memory, so a restart cancels them.

## Defaults that fail closed

- There is no default admin password. Without `INITIAL_ADMIN_PASSWORD` no admin exists.
- There is no default `JWT_SECRET`. If unset, a random one is generated and saved with mode 0600 next to the database.
- Integration credentials are stored encrypted.

## Put it behind HTTPS

The portal is not defended against being exposed to the internet without TLS. Terminate TLS at a reverse proxy or the Helm ingress. With `COOKIE_SECURE=auto`, the session cookie is marked `Secure` when the request arrives over HTTPS or with `X-Forwarded-Proto: https`. Set `RP_ID` to your domain if you use passkeys.

Anyone signed in can add titles to Radarr or Sonarr without approval, so create accounts only for people you trust with that.

The full list of controls and what is out of scope is in the [threat model](../THREAT_MODEL.md). Report vulnerabilities through the repository's [security policy](https://github.com/ohallord/media-manager/security/policy), not a public issue.
