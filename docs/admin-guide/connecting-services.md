---
title: Connecting services
description: Connect Radarr, Sonarr, SABnzbd, TMDb, Fanart.tv, Syncthing, SMTP and Plex, Emby or Jellyfin to Cinebarn from the Admin Setup page.
---

# Connecting services

Open **Admin → Setup** and expand a service row. Settings are stored in the database, not in environment variables. Every service is optional.

API keys, tokens and the SMTP password are encrypted with a key derived from `JWT_SECRET`. If that secret is lost or changed, the key field reads "Saved key can't be read": enter it again, or restore the old `JWT_SECRET`. Releases from before this encryption cannot read the encrypted values, so after a downgrade you must enter them again.

| Service | What you enter | What it enables |
| --- | --- | --- |
| Radarr, Sonarr | API URL and API key (Settings → General) | One-click add, queue, calendar, collections |
| SABnzbd | API URL and API key | Download dashboard |
| TMDb | Free API key from themoviedb.org | Posters, Coming Soon, Trending, title detail |
| Fanart.tv | Free API key | Extra artwork |
| Syncthing | API URL and API key | Folder sync status on Downloads |
| Email (SMTP) | Server details | 2FA codes, password recovery, request-ready and H.265 emails |

## Plex, Emby and Jellyfin

Under **Setup → Media servers**, expand a server, enter its URL and token (Plex token, or an API key from the Emby or Jellyfin dashboard), press **Test**, then **Save**. **Sync now** runs a sync at once. Otherwise play counts sync every `PLAYBACK_SYNC_INTERVAL_HOURS` (default 6).

If the media server sees your files under a different path from the portal, add a path mapping, for example `/data => /mnt`, so files still match.

You can use any combination of the three. Counts from several servers are merged per title.
