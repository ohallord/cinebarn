---
title: "Maintainerr alternatives for Jellyfin, Plex and Emby"
description: "Compare Maintainerr, Janitorr, Reclaimerr, Deleterr and Cinebarn: which media servers each supports, whether deletion is automatic, and which one to pick."
---

# Maintainerr alternatives for Jellyfin, Plex and Emby

These tools all remove movies and shows that nobody watches. The main difference is who decides: a rule on a schedule, or a person looking at a list.

Maintainerr itself supports Jellyfin and Emby as well as Plex, so you may not need an alternative for that reason alone. Facts about other projects come from their READMEs, checked in December 2026.

| | Media servers | How it deletes | License |
| --- | --- | --- | --- |
| [Maintainerr](https://github.com/Maintainerr/Maintainerr) | Plex, Jellyfin, Emby | Your rules, after a grace period | MIT |
| [Janitorr](https://github.com/Schaka/janitorr) | Jellyfin, Emby | On age, free disk space or tags. Dry run is on by default | GPL v3 |
| [Reclaimerr](https://github.com/jessielw/Reclaimerr) | Plex, Jellyfin, Emby | Your rules, with protection and approval steps. Can delete on a schedule | GPL v3 |
| [Deleterr](https://github.com/rfsbraz/deleterr) | Plex | Your rules, on a schedule. Has a dry run | MIT |
| Cinebarn | Plex, Jellyfin, Emby | Suggests titles. An admin confirms every deletion | MIT |

## Which one to pick

- **Hands-off cleanup with a "leaving soon" collection:** Maintainerr. Its rules collect matches, wait, then clear them from the media server, Radarr, Sonarr and Seerr.
- **Jellyfin or Emby, driven by free disk space:** Janitorr. Its own README sends Plex users who want a GUI to Maintainerr.
- **Rules plus an approval step:** Reclaimerr.
- **Plex with config in a file:** Deleterr, which can protect titles by genre, actor, collection or streaming availability.
- **Nothing deleted without a person:** Cinebarn. It also finds [duplicate copies](find-duplicate-movies.md) and can [re-encode to H.265](h265-migration.md), which frees space without losing a title.

## Maintainerr vs Cleanuparr

They clean different things. Maintainerr removes titles from your library. [Cleanuparr](https://github.com/Cleanuparr/Cleanuparr) works on the download queue: stalled, blocked or malicious downloads, failed imports and old seeds. You can run both.

## How Cinebarn does it

Play counts from Plex, Jellyfin and Emby are merged per title. **Admin → Cleanup** lists movies and whole series that were never played, or not played for a number of days you set, largest first. You select titles and confirm.

!!! warning
    Deletion removes the files from disk and cannot be undone. Cinebarn does not tell Radarr or Sonarr, so unmonitor a title there if you do not want it downloaded again. Maintainerr and Janitorr handle that step for you.

See [delete unwatched movies and TV shows](delete-unwatched.md) for the steps.

## Related

- [Free up disk space on a Plex or Jellyfin server](free-up-disk-space.md)
- [Full comparison with other tools](../user-guide/comparison.md)
