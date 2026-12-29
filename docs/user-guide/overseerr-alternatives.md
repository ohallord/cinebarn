---
title: "Overseerr alternatives for Plex, Jellyfin and Emby"
description: "Overseerr is archived. What to use instead: Seerr (the Overseerr and Jellyseerr merger), Ombi or Cinebarn, with media server support and when to pick each."
---

# Overseerr alternatives for Plex, Jellyfin and Emby

The Overseerr repository is archived, and its README points to [Seerr](https://github.com/seerr-team/seerr), which merges Overseerr and Jellyseerr. If you want the same kind of app, move to Seerr. Look at the others if you want a separate codebase, or requests in the same place as duplicate and disk space cleanup.

Facts about other projects come from their own pages, checked in December 2026.

| | [Seerr](https://github.com/seerr-team/seerr) | [Ombi](https://github.com/Ombi-app/Ombi) | Cinebarn |
| --- | --- | --- | --- |
| Main job | Requests and discovery | Requests | Requests plus library inventory, duplicates and cleanup |
| Media servers | Plex, Jellyfin, Emby, one integration at a time | Plex and Emby named in its README | Plex, Jellyfin and Emby, any combination |
| Approval | Yes, with granular permissions | Yes, with auto-approve per user | Optional, with roles and quotas |
| Notifications | Several notification agents | Custom notifications | Email when a request is ready |
| Music requests | Not listed | Yes, through Lidarr | No |
| License | MIT | GPL v2 | MIT |

## Seerr vs Jellyseerr vs Overseerr

They are one project now. Overseerr was the Plex app, Jellyseerr was the fork that added Jellyfin and Emby, and Seerr is the combined successor. Follow the [Seerr release notes](https://docs.seerr.dev/blog/seerr-release/) to move an existing install.

**Pick Seerr if** you want discovery pages, granular permissions, or alerts in several chat apps.

## Ombi vs Overseerr

Ombi is a separate codebase. Its README lists movie, TV and music requests, automatic approval for chosen users, and a landing page that shows whether the server is up.

**Pick Ombi if** people also request music.

## Where Cinebarn fits

Cinebarn starts from the files you already have. One search box covers your library and Radarr/Sonarr, so people see what you own before they ask. The same portal [ranks duplicate copies](../admin-guide/find-duplicate-movies.md), [suggests unwatched titles](../admin-guide/delete-unwatched.md) and can [convert H.264 to H.265](../admin-guide/h265-migration.md).

It has fewer request features than Seerr: approval is simpler, and email is the only notification. It does not import requests from Overseerr, Jellyseerr or Ombi.

**Pick Cinebarn if** you want requests and library cleanup in one app, or you run Plex and Jellyfin side by side. You can also run it next to Seerr and leave requests there.

## Try it

1. Follow the [quick start](../getting-started.md).
2. [Connect Radarr, Sonarr and your media server](../admin-guide/connecting-services.md).
3. [Set up accounts and approval for friends and family](family-requests.md).

## Related

- [Full comparison, including Tautulli and Maintainerr](comparison.md)
- [Maintainerr alternatives](../admin-guide/maintainerr-alternatives.md)
