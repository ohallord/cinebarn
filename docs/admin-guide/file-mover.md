---
title: Verified file mover
description: How the Media Manager watcher copies finished downloads into the library, checks the copy, and only then truncates the source. Setup, log markers and failure behaviour.
---

# Verified file mover

The watcher (`python3 main.py watch`) monitors the folders in `SOURCE_DIRECTORIES`. When a new file scores higher than every copy already in the library, or there is no copy yet, it moves the file into place.

## The sequence

1. Copy the file into the library.
2. Check that the copy exists and has the same non-zero size as the source (`[COPY_VERIFIED]`).
3. Truncate the source to zero bytes (`[SOURCE_TRUNCATED]`).

A failed check leaves the source untouched and logs `[COPY_FAILED]`. Every move, failed or not, gets a row in the audit log. The mover never deletes a download.

TV episodes are matched by series, season and episode and land in the show's `Season N/` folder, never loose in the library root. The mover never deletes the old copy of an episode.

## Set it up

1. Set `SOURCE_DIRECTORIES` ([configuration](../configuration.md#watcher-folders)).
2. Install the service with `./install.sh`. It creates `media-manager-watcher.service`.
3. Give the web app and the watcher the same `WATCHER_HEARTBEAT_TOKEN`, so Admin → Logs can show whether the watcher is alive.
4. Optional: install [FileBot](https://www.filebot.net/) and set `FILEBOT_SCRIPTS_PATH` if you want files renamed after the move.

Follow it live with `journalctl -u media-manager-watcher -f`, or open **Admin → Logs**.

## If a file did not move

- A lower-quality file is skipped on purpose. The log says so.
- Check the folder permissions. The watcher user needs write access to the library.
- Run `bash scripts/fix_permissions.sh` for a report of root-owned library files. It changes nothing without `--apply`.
