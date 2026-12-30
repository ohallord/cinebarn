# Changelog

User-visible changes to Cinebarn should be recorded here. The layout follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Documentation: Overseerr, Maintainerr and Tdarr alternatives compared, and a guide to Radarr and Sonarr hardlinks.

### Changed

- Documentation site: more specific titles on the overview pages, shorter meta descriptions where they ran past 160 characters, smaller screenshots, lazy-loaded screenshots below the first one on a page, and lowercase aliases for `/FEATURES/`, `/INSTALL/`, `/SYSTEM_DESIGN/` and `/THREAT_MODEL/`.
- Hardlink guide: the opening now says Radarr or Sonarr hardlinks need the same filesystem, one parent mount, matching paths and write permission. The homepage also links to the H.265 migration guide.

## v1.66.6 to v1.67.3

### Security

- Cross-site writes are refused, request quota is reserved before an auto-approved add, log messages stay on one line, host paths are hidden from non-admins, accounts without a password need a fresh sign-in for sensitive changes, the watcher heartbeat verifies TLS by default, and minimum dependency versions were raised.

### Added

- A GitHub release is created when a release pull request merges.
- Documentation readable by search engines and LLM agents, search-friendly titles, and new how-to pages.

### Fixed

- Docker: `/config` is created and owned by the app user, so a new named volume is writable.
- `.env.example`: `SOURCE_DIRECTORIES` is quoted, so `source .env` keeps the JSON intact.
- Removed the passkey button from the sign-in card; passkey sign-in was never available.
- Documentation corrections, including how stored credentials are protected.

### Security

- Integration API keys, tokens and the SMTP password are now encrypted in the database with a key derived from `JWT_SECRET`. Existing rows are encrypted when the web app starts. After a downgrade, or if `JWT_SECRET` changes, enter them again.

## Releases after v1.46.1, up to v1.66.5

### Added

- Sign-in with Plex, Jellyfin, Emby or an OpenID Connect provider, and authenticator-app (TOTP) second step with recovery codes.
- Per-user permissions, a request approval queue and request quotas, with an Approvals page and role presets.
- Email when a requested title becomes available.
- Optional modules (H.265, cleanup, playback, downloads) that can be switched off.
- H.265 encoders for Intel QSV, VAAPI and software x265. QSV and VAAPI are untested on real hardware.
- Several portal replicas on Postgres.
- Phone layout with a bottom tab bar, library filter sheet, and Add to Home Screen install.
- Collection progress in title details, and a Plex/Emby/Jellyfin setup form.
- `GOVERNANCE.md`, `ROADMAP.md`, `docs/THREAT_MODEL.md`, a documentation site, Dependabot, and a license check with SBOM in CI.

### Changed

- The product is now Cinebarn (formerly Media Manager, then briefly Reelhouse), with a new logo and colors. The repository is `github.com/ohallord/cinebarn`.
- Grouped admin navigation, a Modules page, a first-run checklist, and accessibility fixes for contrast, focus and touch targets.
- The container image uses Python 3.15. Python 3.11 is still the minimum.
- Daily log retention, which only reports what it would delete until `LOG_RETENTION_DRY_RUN=false`.

### Fixed

- TV episodes are filed into season folders, duplicates group by series, and Delete-Worse keeps the organized copy.
- The watcher can share the portal's SQLite database (`MM_DB_PATH`), and `install.sh` runs it under the repo's virtualenv.
- The storage volume is checked before deletes and purges.
- Two-factor codes for users set to phone are emailed, since there is no SMS sender.

### Security

- Password guessing is limited per username, new passwords need 10 characters, and changing your own contact details or 2FA method asks for the password.
- Framing is refused, API docs are off, HTTPS responses carry HSTS, API keys are not forwarded on cross-host redirects, and SMTP TLS is verified.
- Symlinked sources, traversal names and stray worker paths are refused; host and requester details are hidden from non-admins.
- Closed findings on password-reset brute force, stored XSS, the default JWT secret and queue authorization.
- Password changes revoke older sessions, disabled users are blocked, and there are no default Postgres credentials or watcher token.
- Search no longer shows host file paths to non-admins, and admin and request checks are enforced on the server.
- H.265 worker crash recovery only touches files inside configured folders.

## Version tags through v1.46.1

The table lists recorded version tags through v1.46.1, newest first, in the order they were listed. Later releases are summarized above, without per-tag notes.

What was checked for each row: the tag exists, and its tag commit is a version bump. The date is the recorded tag-commit time, copied as stored. It is not a release announcement. GitHub had no releases for these tags when this file was drafted. One value, v1.24.2, is stored with a `-06:00` offset. The others use `+00:00`. None of those strings were rewritten.

What was not checked: which features or fixes belong to a tag. The notes column says unknown for that reason. Commit subjects grouped between tags were not used, because that grouping was not a verified revision range.

| Tag | Tag-commit date (recorded) | Notes |
| --- | --- | --- |
| v1.46.1 | 2026-11-06T23:03:10+00:00 | unknown |
| v1.46.0 | 2026-11-06T21:45:03+00:00 | unknown |
| v1.45.2 | 2026-10-20T22:54:54+00:00 | unknown |
| v1.45.1 | 2026-10-20T21:31:54+00:00 | unknown |
| v1.45.0 | 2026-10-17T22:46:09+00:00 | unknown |
| v1.44.0 | 2026-10-10T21:10:00+00:00 | unknown |
| v1.43.5 | 2026-10-10T20:59:24+00:00 | unknown |
| v1.43.4 | 2026-10-04T22:01:06+00:00 | unknown |
| v1.43.3 | 2026-10-04T21:47:11+00:00 | unknown |
| v1.43.2 | 2026-10-04T21:40:28+00:00 | unknown |
| v1.43.1 | 2026-10-04T21:26:09+00:00 | unknown |
| v1.43.0 | 2026-10-04T21:05:40+00:00 | unknown |
| v1.42.0 | 2026-10-04T20:38:49+00:00 | unknown |
| v1.41.0 | 2026-10-04T20:33:02+00:00 | unknown |
| v1.40.1 | 2026-10-04T20:25:42+00:00 | unknown |
| v1.40.0 | 2026-10-04T20:18:35+00:00 | unknown |
| v1.39.1 | 2026-10-04T17:11:25+00:00 | unknown |
| v1.39.0 | 2026-10-03T18:20:08+00:00 | unknown |
| v1.38.0 | 2026-10-03T16:29:09+00:00 | unknown |
| v1.37.6 | 2026-10-03T15:14:29+00:00 | unknown |
| v1.37.5 | 2026-10-03T14:59:15+00:00 | unknown |
| v1.37.4 | 2026-10-02T22:18:07+00:00 | unknown |
| v1.37.3 | 2026-10-02T21:57:27+00:00 | unknown |
| v1.37.2 | 2026-10-02T20:03:49+00:00 | unknown |
| v1.37.1 | 2026-10-02T18:05:12+00:00 | unknown |
| v1.37.0 | 2026-10-02T17:47:39+00:00 | unknown |
| v1.36.0 | 2026-10-02T17:38:17+00:00 | unknown |
| v1.35.0 | 2026-10-02T17:35:11+00:00 | unknown |
| v1.34.0 | 2026-10-02T17:30:14+00:00 | unknown |
| v1.33.0 | 2026-10-02T17:24:41+00:00 | unknown |
| v1.32.0 | 2026-10-02T17:18:16+00:00 | unknown |
| v1.31.0 | 2026-10-02T17:11:21+00:00 | unknown |
| v1.30.0 | 2026-10-02T16:59:30+00:00 | unknown |
| v1.29.1 | 2026-10-02T16:56:02+00:00 | unknown |
| v1.29.0 | 2026-10-02T16:41:45+00:00 | unknown |
| v1.28.0 | 2026-10-02T16:18:24+00:00 | unknown |
| v1.27.0 | 2026-09-21T21:22:31+00:00 | unknown |
| v1.26.0 | 2026-09-21T20:49:59+00:00 | unknown |
| v1.25.0 | 2026-09-21T19:32:43+00:00 | unknown |
| v1.24.2 | 2026-08-22T23:07:39-06:00 | unknown |
| v1.24.1 | 2026-08-22T23:40:03+00:00 | unknown |
| v1.24.0 | 2026-08-22T22:58:07+00:00 | unknown |
| v1.23.3 | 2026-08-22T18:43:37+00:00 | unknown |
| v1.23.2 | 2026-08-22T18:08:31+00:00 | unknown |
| v1.23.1 | 2026-08-22T17:59:05+00:00 | unknown |
| v1.23.0 | 2026-08-22T17:33:34+00:00 | unknown |
| v1.22.0 | 2026-08-22T17:06:11+00:00 | unknown |
| v1.21.0 | 2026-08-22T16:53:50+00:00 | unknown |
| v1.20.5 | 2026-08-22T04:13:51+00:00 | unknown |
| v1.20.4 | 2026-08-21T22:30:23+00:00 | unknown |
| v1.20.3 | 2026-08-21T21:23:49+00:00 | unknown |
| v1.20.2 | 2026-08-16T20:36:57+00:00 | unknown |
| v1.20.1 | 2026-08-16T20:27:20+00:00 | unknown |
| v1.20.0 | 2026-08-16T19:48:13+00:00 | unknown |
| v1.19.0 | 2026-08-16T19:21:37+00:00 | unknown |
| v1.18.5 | 2026-08-16T19:03:39+00:00 | unknown |
| v1.18.4 | 2026-08-16T18:40:33+00:00 | unknown |
| v1.18.3 | 2026-08-10T21:02:31+00:00 | unknown |
| v1.18.2 | 2026-08-10T01:07:46+00:00 | unknown |
| v1.18.1 | 2026-08-10T00:34:30+00:00 | unknown |
| v1.18.0 | 2026-08-10T00:12:49+00:00 | unknown |
| v1.17.2 | 2026-08-09T21:19:06+00:00 | unknown |
| v1.17.1 | 2026-08-09T20:45:35+00:00 | unknown |
| v1.17.0 | 2026-08-09T20:05:36+00:00 | unknown |
| v1.16.0 | 2026-08-09T19:48:32+00:00 | unknown |
| v1.15.0 | 2026-08-09T19:34:52+00:00 | unknown |
| v1.14.0 | 2026-08-09T19:24:57+00:00 | unknown |
| v1.13.0 | 2026-08-09T19:15:33+00:00 | unknown |
| v1.12.0 | 2026-08-09T19:06:10+00:00 | unknown |
| v1.11.2 | 2026-08-09T16:38:28+00:00 | unknown |
| v1.11.1 | 2026-08-09T16:23:54+00:00 | unknown |
| v1.11.0 | 2026-08-09T13:56:23+00:00 | unknown |
| v1.10.14 | 2026-08-09T13:23:01+00:00 | unknown |
| v1.10.13 | 2026-08-09T04:07:13+00:00 | unknown |
| v1.10.12 | 2026-08-08T21:30:06+00:00 | unknown |
| v1.10.11 | 2026-08-08T21:22:33+00:00 | unknown |
| v1.10.10 | 2026-08-07T15:59:16+00:00 | unknown |
| v1.10.9 | 2026-08-07T15:46:45+00:00 | unknown |
| v1.10.8 | 2026-08-07T15:35:31+00:00 | unknown |
| v1.10.7 | 2026-08-07T15:27:12+00:00 | unknown |
| v1.10.6 | 2026-08-07T15:09:57+00:00 | unknown |
| v1.10.5 | 2026-08-07T14:59:22+00:00 | unknown |
| v1.10.4 | 2026-08-06T19:10:21+00:00 | unknown |
| v1.10.3 | 2026-08-06T19:04:39+00:00 | unknown |
| v1.10.2 | 2026-08-06T19:02:19+00:00 | unknown |
| v1.10.1 | 2026-08-06T18:56:21+00:00 | unknown |
| v1.10.0 | 2026-08-06T02:14:24+00:00 | unknown |
| v1.9.0 | 2026-08-06T02:12:07+00:00 | unknown |
| v1.8.2 | 2026-08-06T02:00:36+00:00 | unknown |
| v1.8.1 | 2026-08-06T01:52:34+00:00 | unknown |
| v1.8.0 | 2026-08-06T01:43:14+00:00 | unknown |
| v1.7.0 | 2026-08-06T01:38:05+00:00 | unknown |
| v1.6.0 | 2026-08-06T01:36:27+00:00 | unknown |
| v1.5.0 | 2026-08-06T01:34:58+00:00 | unknown |
| v1.4.0 | 2026-08-06T01:30:42+00:00 | unknown |
| v1.3.0 | 2026-08-06T01:23:48+00:00 | unknown |
| v1.2.10 | 2026-08-01T03:05:48+00:00 | unknown |
| v1.2.9 | 2026-08-01T03:03:08+00:00 | unknown |
| v1.2.8 | 2026-08-01T03:01:25+00:00 | unknown |
| v1.2.7 | 2026-08-01T02:56:50+00:00 | unknown |
| v1.2.6 | 2026-08-01T02:53:16+00:00 | unknown |
| v1.2.5 | 2026-08-01T02:49:29+00:00 | unknown |
| v1.2.4 | 2026-08-01T02:41:57+00:00 | unknown |
| v1.2.3 | 2026-08-01T02:35:36+00:00 | unknown |
| v1.2.2 | 2026-08-01T02:30:19+00:00 | unknown |
| v1.2.1 | 2026-08-01T02:16:45+00:00 | unknown |
| v1.2.0 | 2026-08-01T02:09:40+00:00 | unknown |
| v1.1.4 | 2026-07-29T21:07:18+00:00 | unknown |
| v1.1.3 | 2026-07-29T20:03:59+00:00 | unknown |
| v1.1.2 | 2026-07-27T03:24:45+00:00 | unknown |
| v1.1.1 | 2026-07-27T02:46:59+00:00 | unknown |
| v1.1.0 | 2026-07-27T02:24:13+00:00 | unknown |
