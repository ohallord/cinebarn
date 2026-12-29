---
title: Find and remove duplicate movies in Plex, Jellyfin and Radarr
description: Find duplicate movies and TV episodes in a Plex, Jellyfin, Emby, Radarr or Sonarr library, keep the best quality copy, and preview every deletion first.
---

# Find and remove duplicate movies and TV episodes

A library often ends up with two copies of the same movie: an old 1080p file next to a new 4K one, or a loose download beside the organized copy. Cinebarn scans the folders your media server reads, groups the copies and marks the one to keep.

## 1. Scan your library

[Install Cinebarn](../getting-started.md), point `MEDIA_DIRECTORIES` at your movie and TV folders, and run a library scan. The scan reads the files themselves, so it works whether you use Plex, Jellyfin, Emby or only Radarr and Sonarr.

## 2. Review the duplicate groups

![Duplicate movie finder: copies ranked by quality score](../screenshots/duplicates.png)

Open **Admin → Duplicates**. Each group shows the recommended copy with its resolution, codecs, size and quality score, and the others with resolution, size and score. Groups with the most space to recover are listed first.

Copies are ranked by an additive quality score: resolution, source and HDR tags read from the file path, audio codec, repack, and a bitrate bonus, so a 1080p Remux can outrank a weak 4K file. Atmos, DTS-HD and DTS:X are read from the file's audio stream. Files scanned by an earlier version get that credit once they are scanned again or re-probed (**Admin → H.265 Migration**, probe backfill). See [duplicate ranking](duplicates-and-cleanup.md#duplicates) for the full rules.

## 3. Preview, then delete

Print the keep and delete plan before you remove anything. This deletes nothing:

```bash
python3 main.py dedupe-preview
```

When the plan looks right, delete one group at a time or all the lower-quality copies at once. Each asks you to confirm.

!!! warning
    Deletion removes the files from disk and cannot be undone. Cinebarn does not tell Radarr or Sonarr, so check the title there: a monitored movie or episode that they think is missing can be downloaded again.

## Other duplicate finders for Plex and Jellyfin

- **[Cleanarr](https://github.com/se1exin/Cleanarr)** is a small web UI that finds and deletes duplicate and sample files. It works with Plex only.
- **[Plex DupeFinder](https://github.com/l3uddz/plex_dupefinder)** is a Python script for Plex that scores each version and removes the lowest, one by one or in bulk.
- **Cinebarn** reads the files on disk, so it needs no media server, and works the same for Plex, Jellyfin and Emby.

Checked in December 2026 against each project's README.

## Why Radarr and Sonarr leave duplicate files

Radarr tracks one file per movie, and Sonarr one per episode. A copy they did not import, such as a manual download or a file from an older setup, stays on disk without showing up there. If the second copy is in your download folder, it may be a normal import that could not be hardlinked: see [Radarr or Sonarr hardlinks not working](radarr-sonarr-hardlinks.md).

## Related

- [Free up disk space on a media server](free-up-disk-space.md)
- [How Cinebarn compares with other tools](../user-guide/comparison.md)
