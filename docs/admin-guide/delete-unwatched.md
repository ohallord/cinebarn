---
title: Delete unwatched movies and TV shows from Plex or Jellyfin
description: "Find movies and series that nobody has watched on Plex, Jellyfin or Emby, see how much space they use, and delete only the ones you select."
---

# Delete unwatched movies and TV shows from Plex, Jellyfin or Emby

Cinebarn reads play counts from your media servers and suggests titles that were never played, or not played for a long time. It does not delete on a schedule. You review the list, select titles and confirm.

!!! warning
    Deletion removes the files from disk and cannot be undone.

![Cleanup wizard listing unwatched titles](../screenshots/cleanup.png)

## Before you start

[Connect Plex, Emby or Jellyfin](connecting-services.md#plex-emby-and-jellyfin) so there are play counts to read. A title that has not been synced yet is never suggested, and a series is suggested only when every episode has play data.

## Find unwatched titles

1. Open **Admin → Cleanup**.
2. On **Settings**, set the limits separately for movies and TV. By default a title that was never played is suggested after 180 days in the library, and a played one after 365 days without a play.
3. On **Review**, check each suggestion. The largest come first.
4. On **Confirm**, delete the titles you selected.

TV shows are suggested as a whole series, not episode by episode.

## Stop a deleted title from coming back

Cinebarn does not tell Radarr or Sonarr about a deletion. Unmonitor the title there if you do not want it downloaded again.

## Related

- [Free up disk space](free-up-disk-space.md)
- [Find and remove duplicate movies](find-duplicate-movies.md)
- [Maintainerr, Janitorr and Reclaimerr compared](maintainerr-alternatives.md), if you want deletion to run on rules
