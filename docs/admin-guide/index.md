---
title: Admin guide
description: Run Cinebarn day to day. Connect services, set paths, manage users, and operate the file mover, cleanup wizard and H.265 worker.
---

# Admin guide

The Admin menu opens Setup, Paths, Users, Approvals, Playback, Downloads, Duplicates, Cleanup, H.265 and Logs. Approvals is also visible to anyone with the manage-requests permission.

| Page | Use it to |
| --- | --- |
| Setup | [Connect services](connecting-services.md) |
| Paths | Choose the folders the scanner walks |
| Users | Create accounts, edit permissions and quotas, force password resets, see last logins |
| Approvals | Approve or decline pending requests ([users and security](users-and-security.md#approving-requests-and-editing-permissions-in-the-ui)) |
| Playback | Read play counts for every movie and series |
| Downloads | See the Radarr/Sonarr queue next to SABnzbd and Syncthing |
| Duplicates | [Review ranked duplicate groups](duplicates-and-cleanup.md) |
| Cleanup | [Run the cleanup wizard](duplicates-and-cleanup.md#cleanup-wizard) |
| H.265 | [Plan and run conversions](h265-migration.md) |
| Logs | Watch live events and the mover audit trail |

Three processes can run. The web portal is the only one that opens the database. The watcher and the H.265 worker are optional host services. See [installation](../INSTALL.md#running-as-background-services-systemd).

## Optional modules

Under Setup, Optional modules, switch off the parts this install does not use: H.265, Cleanup and Duplicates, Playback, and Downloads (with its outage alerts). Changes apply at once and the menu entries disappear. If the environment variable `MM_DISABLED_FEATURES` lists a module, its toggle is locked off until the variable is removed and the portal restarts.

## Alerts

Admins get one email when Radarr, Sonarr or SABnzbd stops responding, or when Radarr or Sonarr cannot reach its download client, and one when it recovers. Status shows on Admin → Integrations. Email needs the SMTP integration.

## Disk space

The portal watches every monitored storage directory and colours capacity against thresholds.
