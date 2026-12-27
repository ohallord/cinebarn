---
title: Verified file mover
description: How the Cinebarn watcher copies finished downloads into the library, checks the copy, and only then truncates the source. Setup, log markers and failure behaviour.
---

# Verified file mover

The watcher (`python3 main.py watch`) monitors the folders in `SOURCE_DIRECTORIES`. When a new file scores higher than every copy already in the library, or there is no copy yet, it moves the file into place. The mover does not yet read source or HDR tags from the new file's name, so it can rate a download lower than the library scan would.

## The sequence

1. Copy the file into the library.
2. Check that the copy exists and has the same non-zero size as the source (`[COPY_VERIFIED]`).
3. Truncate the source to zero bytes (`[SOURCE_TRUNCATED]`).

A failed size check logs `[COPY_FAILED]`; a copy error is logged only. Either way the source is untouched. Every completed copy, quality skip and failed size check gets a row in the audit log; other errors are written to the logs. The mover never deletes a download.

TV episodes are matched by series, season and episode and land in the show's `Season N/` folder, never loose in the library root. The mover never deletes the old copy of an episode.

## How a new file is compared

The download must score higher than every copy already in the library, using the [duplicate ranking](duplicates-and-cleanup.md#duplicates) rules. Renaming removes release tags, so when an existing file name has no source tag, a new file gets no extra points for saying BluRay, Remux or PROPER. An HDR tag counts against an untagged copy only if that copy was probed as SDR.

## Set it up

1. Install the service with `./install.sh`. It creates `media-manager-watcher.service`.
2. Put `SOURCE_DIRECTORIES` ([format](../configuration.md#watcher-folders)) and `MEDIA_DIRECTORIES` in `/etc/media-manager/watcher.env`. The service does not read `.env`. See [watcher settings](../INSTALL.md#watcher-settings).
3. If the portal serves on 8088 (a clone install), also set `WATCHER_HEARTBEAT_URL=http://127.0.0.1:8088/api/v1/watcher/heartbeat` there; the default is port 18088. Then run `sudo systemctl restart media-manager-watcher`.
4. Give the web app and the watcher the same `WATCHER_HEARTBEAT_TOKEN`, so Admin → Logs can show whether the watcher is alive.
5. Optional: install [FileBot](https://www.filebot.net/) on the watcher's `PATH` to rename moved files. An episode already in `Season N/` is renamed within that show's folder, and keeps its name if the new one is taken.

Follow it live with `tail -f media_manager.log` in the install directory, or open **Admin → Logs**.

## If a file did not move

- A lower-quality file is skipped on purpose. The log says so.
- Check the folder permissions. The watcher user needs write access to the library.
- Run `bash scripts/fix_permissions.sh` for a report of root-owned library files. It changes nothing without `--apply`.
