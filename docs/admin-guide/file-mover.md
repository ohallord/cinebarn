---
title: Verified file mover
description: How the Cinebarn watcher copies finished downloads into the library, checks the copy, and only then truncates the source. Setup, log markers and failure behaviour.
---

# Verified file mover

The watcher (`python3 main.py watch`) monitors the folders in `SOURCE_DIRECTORIES`. When a new file scores higher than every copy already in the library, or there is no copy yet, it copies the file into place and then truncates the source. A symlink, or a path that resolves outside its watched folder, is left alone (`[SKIPPED_SYMLINK]`).

## The sequence

1. Copy the file into the library.
2. Check that the copy exists and has the same non-zero size as the source (`[COPY_VERIFIED]`).
3. Truncate the source to zero bytes in place. The truncate does not follow a symlink (`[SOURCE_TRUNCATED]`).

A failed size check logs `[COPY_FAILED]`; a copy error is logged only. Either way the source is untouched. Every completed copy, quality skip and failed size check gets a row in the audit log; other errors are written to the logs. The mover never deletes a download.

TV episodes are matched by series, season and episode and land in the show's `Season N/` folder, never loose in the library root. A series name of `.` or `..` is refused and the source stays put. The mover never deletes the old copy of an episode.

## How a new file is compared

The download must score higher than every copy already in the library, using the [duplicate ranking](duplicates-and-cleanup.md#duplicates) rules.

Renaming removes release tags, so when an existing file name has no source tag, a new file gets no extra points for saying BluRay, Remux or PROPER. Penalties, such as CAM, still apply. An HDR tag on the new file adds points only when the library copy's name has no HDR tag and that copy was probed as SDR. Dolby Vision without an HDR10 fallback stays a penalty either way.

Atmos, DTS-HD and DTS:X come from the audio stream, not the file name. A stored row whose codec is plain DTS, TrueHD or E-AC-3 (no subtype yet) and whose probe version is under 2 is probed again for this comparison only. The stored score is not rewritten. If that probe fails, those extra points are left off the new file, so an audio-only upgrade waits until the library copy is probed (**Admin → H.265 Migration**, probe backfill).

## Set it up

1. Install the service with `./install.sh`. It creates `media-manager-watcher.service`.
2. Put `SOURCE_DIRECTORIES` ([format](../configuration.md#watcher-folders)) and `MEDIA_DIRECTORIES` in `/etc/media-manager/watcher.env`. The service does not read `.env`. See [watcher settings](../INSTALL.md#watcher-settings).
3. If the portal serves on 8088 (a clone install), also set `WATCHER_HEARTBEAT_URL=http://127.0.0.1:8088/api/v1/watcher/heartbeat` there; the default is port 18088. Then run `sudo systemctl restart media-manager-watcher`.
4. Give the web app and the watcher the same `WATCHER_HEARTBEAT_TOKEN`, so Admin → Logs can show whether the watcher is alive.
5. Optional: install [FileBot](https://www.filebot.net/) on the watcher's `PATH` to rename moved files. An episode the mover already put in `Show/Season N/` stays in that show folder. If the new name is taken, FileBot skips the rename. It does not clean other files out of that season folder. If FileBot cannot identify a Sonarr-named episode, the watcher files it from the filename unless that episode number is already in the season folder.

Follow it live with `tail -f media_manager.log` in the install directory, or open **Admin → Logs**.

## If a file did not move

- A lower-quality file is skipped on purpose. The log says so.
- `[SKIPPED_SYMLINK]` means the download is a symlink, or it resolves outside the watched folder. The source is not truncated.
- A DTS, TrueHD or E-AC-3 library copy that cannot be re-probed can block an audio-only upgrade. Run the probe backfill, then let the download arrive again.
- Check the folder permissions. The watcher user needs write access to the library.
- Run `bash scripts/fix_permissions.sh` for a report of root-owned library files. It changes nothing without `--apply`.
