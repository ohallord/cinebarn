---
title: "Radarr or Sonarr hardlinks not working: how to fix it"
description: "Radarr and Sonarr copy instead of hardlinking when downloads and library are on different mounts. How to check, fix Docker paths, and handle two disks."
---

# Radarr or Sonarr hardlinks not working

If every import takes a while and uses the disk space twice, Radarr or Sonarr is copying instead of hardlinking. A hardlink is a second name for the same file, so it uses no extra space.

Hardlinks work only when all of these are true:

- The download and the library sit on the **same filesystem**. A hardlink cannot cross disks, shares or Docker volumes that the container sees as separate filesystems.
- Docker mounts **one parent folder**, such as `/data`, into the download client, Radarr and Sonarr. Separate `/downloads` and `/movies` mounts look like two filesystems even on one disk.
- Each app sees those folders at **matching paths**. If qBittorrent reports `/downloads` and Radarr looks in `/data/downloads`, the import cannot hardlink.
- The Radarr or Sonarr user has **write permission** on the library folder, so it can create the second name.

If any of those is missing, the import falls back to a full copy.

## Check whether a file is hardlinked

Compare the download with the library copy on the host:

```bash
stat -c '%i %h %n' "/data/downloads/Movie.mkv" "/data/media/Movies/Movie.mkv"
```

The first number is the inode and the second is the link count. The same inode on both lines means a hardlink. Different inodes mean two full copies.

## Usual causes

1. **Two Docker volumes.** With `/downloads` and `/movies` mounted separately, the container sees two filesystems, even if both folders are on one disk.
2. **Two disks or shares.** A hardlink cannot cross filesystems.
3. **The setting is off.** In Radarr or Sonarr, open **Settings → Media Management**, show advanced settings, and check **Use Hardlinks instead of Copy**.
4. **The filesystem has no hardlinks,** such as exFAT.

## Fix it in Docker

Mount one parent folder into the download client, Radarr and Sonarr, at the same path in each:

```yaml
services:
  radarr:
    volumes:
      - /srv/data:/data
  qbittorrent:
    volumes:
      - /srv/data:/data
```

Then set the download folder to `/data/downloads` and the root folder to `/data/media/Movies`. The [TRaSH Guides](https://trash-guides.info/File-and-Folder-Structure/) cover this layout for each platform.

Copies made before the fix stay as copies.

## When hardlinks can't work

Downloads on a fast SSD and a library on a big disk, or a folder synced from a seedbox, are separate filesystems. A full copy is the only option, so what is left is freeing the source safely.

If you are still seeding, keep both copies until you are done. If you are not, the [Cinebarn file mover](file-mover.md) copies the file, checks that the sizes match, and then truncates the download to zero bytes. The filename stays, so a sync client does not fetch it again. Use it on folders that Radarr and Sonarr do not import from themselves, so that two programs don't file the same download. See [seedbox and Syncthing downloads](seedbox-syncthing.md).

## Already have duplicates?

Copies that were left in a library folder show up as duplicates. [Find and remove duplicate movies](find-duplicate-movies.md) explains how to rank them and preview a deletion.
