---
title: Let friends and family request movies and TV shows for Plex or Jellyfin
description: "Give friends and family accounts to request movies and TV shows through Radarr and Sonarr, with optional approval, quotas and an email when a title is ready."
---

# Let friends and family request movies and TV shows

People search in Cinebarn, see what you already have, and request the rest. Radarr or Sonarr does the downloading.

## Set it up

1. [Connect Radarr and Sonarr](../admin-guide/connecting-services.md).
2. Create accounts under **Admin → Users**, or turn on [sign-in with Plex, Jellyfin, Emby or OpenID Connect](../admin-guide/users-and-security.md).
3. Choose who needs approval. Under **Users → Edit**, the **Requester** role waits for approval and **Trusted** adds directly. **New-user defaults and quotas** sets this for new accounts.
4. To reach the portal from outside your home, [put it behind HTTPS](../admin-guide/users-and-security.md).
5. Optional: set up email, so people hear when a request is available.

!!! note
    By default any signed-in user can add a title directly. Turn off auto-approve before you invite people if you want to decide what gets downloaded.

## What people see

- One search box covers your library and Radarr/Sonarr, so they see what you own before they ask.
- **Requests** shows each title as pending approval, requested, downloading or available, and a declined request shows the reason if you gave one.
- The portal can be added to a phone's home screen.

## Approve requests

**Approvals** lists pending requests with who asked, the quality profile and the seasons. Approving adds the title to Radarr or Sonarr.

## Related

- [Overseerr alternatives compared](overseerr-alternatives.md)
- [Requests and discovery](requests-and-discovery.md)
- [Cinebarn compared with Seerr (Overseerr and Jellyseerr)](comparison.md), whose permission system is more detailed
