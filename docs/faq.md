---
title: "FAQ: downloads, media servers, GPU and file deletion"
description: Answers about Cinebarn. Does it download, which media servers work, is a GPU required, can it delete my files, and how it differs from Seerr and Maintainerr.
---

# FAQ

## Does Cinebarn download anything?

No. Radarr, Sonarr and your download client do the downloading. Cinebarn adds titles to Radarr and Sonarr, shows their queues, and files finished downloads.

## Does it replace Radarr, Sonarr or my media server?

No. It reads from them and adds to them. It does not stream media.

## Which media servers work?

Plex, Emby and Jellyfin, for play counts and for the "someone is watching" check before an H.265 swap. You can connect any combination.

## Do I need an NVIDIA GPU?

No. The library, search, duplicates, requests and the mover need no GPU. H.265 migration uses NVIDIA NVENC, or Intel QSV or VAAPI (tested only against a fake ffmpeg, not real hardware). Software x265 works if you choose it, but it is very slow. See [installation](INSTALL.md#h265-transcode-worker-host-gpu).

## How can people sign in?

With a password, plus an emailed code or an authenticator app as an optional second step. An admin can also turn on sign-in with Plex, Jellyfin, Emby or an OpenID Connect provider. See [users and security](admin-guide/users-and-security.md).

## Can it delete my files?

Library deletions need an admin's confirmation: Delete-Worse has a dry run, and the cleanup wizard suggests and waits. Two automated jobs you turn on also remove data. The mover empties a source download after a verified copy, and H.265 conversion replaces originals and deletes the kept copies after the retention period.

## Why does the mover truncate instead of delete?

Truncating keeps the filename, so the remote client still sees the file as present and does not download it again. Deleting it would make the client fetch it a second time. The zero-byte file still frees the space. A failed check leaves the source untouched. See [verified file mover](admin-guide/file-mover.md).

## Is there an approval step for requests?

Yes, optionally. Users with auto-approve (the default) add directly. Without it, requests wait as pending until someone with the manage-requests permission approves or declines them. Quotas are available too. See [users and security](admin-guide/users-and-security.md).

## Can I run more than one portal?

Not with SQLite. It is a single-writer file, and the Helm chart refuses more than one replica on it. With Postgres you can run several replicas: set `JWT_SECRET` explicitly, and background jobs and 2FA codes are shared safely between them. See [configuration](configuration.md).

## Where are Radarr and Sonarr set up?

In **Admin → Setup**, not in environment variables. See [connecting services](admin-guide/connecting-services.md).

## How do I reset a lost admin password?

Run `python3 main.py reset-password` on the host.

## How do I run the tests?

Use `bash scripts/run_tests.sh`. It points `DB_PATH` at a throwaway file so tests never touch a real database. CI fails below 90% coverage.

## Where do I ask questions or report bugs?

Questions go to [Discussions](https://github.com/ohallord/cinebarn/discussions). Bugs and feature requests go to [Issues](https://github.com/ohallord/cinebarn/issues). For anything else, email [support@cinebarn.io](mailto:support@cinebarn.io). Report security problems privately: follow the [security policy](https://github.com/ohallord/cinebarn/security/policy) or email [security@cinebarn.io](mailto:security@cinebarn.io).
