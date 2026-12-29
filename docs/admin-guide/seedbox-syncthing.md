---
title: "Move seedbox or Syncthing downloads into your library"
description: "Copy finished downloads from a Syncthing or seedbox folder into your Plex or Jellyfin library, check the copy, then free the space while keeping the filename."
---

# Move Syncthing or seedbox downloads without downloading them again

If you delete a synced download after moving it, the other side can send it again. The Cinebarn file watcher copies the file into your library, checks the copy, and then truncates the source to zero bytes. The filename stays, so the file still looks present, but it uses no space.

!!! warning
    In a folder that syncs both ways, the zero-byte file syncs back to the remote machine. That frees space there too, and it also ends any seeding of that file. Do not watch files you are still seeding.

## How it works

1. A finished file appears in a watched folder, including when Syncthing renames its temporary file to the final name.
2. The watcher waits until the size stops changing and `ffprobe` can read the file.
3. If there is no copy in the library, or the new file scores higher than every copy there, it is copied in.
4. The copy must exist with the same non-zero size before the source is truncated. A failed check leaves the source untouched.

A lower-quality file is left where it is.

## Set it up

List each download folder and its library folder in `SOURCE_DIRECTORIES`:

```bash
SOURCE_DIRECTORIES='[{"from_dir": "/sync/seedbox/Movies", "to_dir": "/mnt/Movies", "type": "movie"}]'
```

Then install the watcher service. [Verified file mover](file-mover.md#set-it-up) has the full steps. The watcher reacts to files as they arrive, so files that were already in the folder when it started are not moved.

## Related

- [Radarr or Sonarr hardlinks not working](radarr-sonarr-hardlinks.md)
- [Verified file mover](file-mover.md)
- [Watcher settings](../INSTALL.md#watcher-settings)
