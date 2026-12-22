---
title: FAQ
description: Answers about Cinebarn. Does it download, which media servers work, is a GPU required, can it delete my files, and how it differs from Seerr and Maintainerr.
---

# FAQ

## Does Cinebarn download anything?

No. Radarr, Sonarr and your download client do the downloading. Cinebarn adds titles to Radarr and Sonarr, shows their queues, and files finished downloads.

## Does it replace Radarr, Sonarr or my media server?

No. It reads from them and adds to them. It does not stream media.

## Which media servers work?

Plex, Emby and Jellyfin, for play counts and for the "someone is watching" check before an H.265 swap. You can connect any combination.

## Do I need a GPU?

Only for H.265 migration. The library, search, duplicates, requests and the mover run without one. The default H.265 path is NVIDIA NVENC. On a host without NVIDIA, `TRANSCODE_ENCODER=auto` tries Intel QSV, then VAAPI. Software x265 is available with `TRANSCODE_ENCODER=software` and is slow. See [H.265 migration](admin-guide/h265-migration.md).

## Can it delete my files?

Only after an admin acts. Delete-Worse has a dry run. The cleanup wizard suggests and waits for confirmation. The mover truncates a source download after a verified copy, which is how it frees the space.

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

Questions go to [Discussions](https://github.com/ohallord/cinebarn/discussions). Bugs and feature requests go to [Issues](https://github.com/ohallord/cinebarn/issues). Security problems follow the [security policy](https://github.com/ohallord/cinebarn/security/policy).
