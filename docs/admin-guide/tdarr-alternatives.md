---
title: "Tdarr alternatives: open source and free H.265 tools"
description: "Tdarr vs Unmanic vs FileFlows vs Cinebarn for converting a Plex or Jellyfin library to H.265: licenses, free tiers, and which one suits your setup."
---

# Tdarr alternatives for converting a library to H.265

Tdarr, Unmanic and FileFlows are general file processors: you describe a pipeline and they run it. Cinebarn does one conversion, H.264 and XviD to H.265 (HEVC), as part of managing the library.

Facts about other projects come from their own pages, checked in December 2026.

| | What it is | Hardware spread | License and cost |
| --- | --- | --- | --- |
| [Tdarr](https://github.com/HaveAGitGat/Tdarr) | Rule-based transcode automation with plugins, using FFmpeg or HandBrake | Many nodes on Windows, Linux and macOS | Proprietary, with a free personal tier |
| [Unmanic](https://github.com/Unmanic/unmanic) | Library optimiser with plugins and a folder monitor | See its docs | GPL v3 |
| [FileFlows](https://fileflows.com/) | Visual flow designer for video, audio, images and more | 1 agent on the free plan, 10 on Personal | Free plan with limits, paid plans |
| Cinebarn | H.265 migration inside a library portal | One GPU host | MIT |

## Which one to pick

- **Several machines, or custom rules for codecs, containers and languages:** Tdarr.
- **An open source, plugin-based Tdarr alternative:** Unmanic.
- **Drag-and-drop pipelines for more than video:** FileFlows.
- **Shrink a Plex or Jellyfin library and see the savings first:** Cinebarn.

Tdarr's README puts the usual saving from H.264 to H.265 at 40 to 50 percent. Your result depends on how efficient your files already are, so measure before you convert everything.

## What Cinebarn does

1. A dry run reports what you would save. Nothing is encoded.
2. A pilot converts a few files you pick.
3. The full run converts the largest savings first.

Every file is verified before it replaces the original, and originals are kept for a number of days you choose. The worker pauses while Plex, Jellyfin or Emby is transcoding, and never swaps a file someone is watching. See [convert your library to H.265](h265-migration.md).

## What it does not do

- No AV1, no audio or subtitle clean-up, and no custom pipelines.
- NVIDIA NVENC is the tested path. Intel QSV and VAAPI are supported but have not been tested on real hardware.
- One worker host, not a cluster.

## Is H.265 worth it?

It helps most with large H.264 files and players that can decode HEVC. A player that can't will make your media server transcode on every play. If space is the goal, [remove duplicate copies](find-duplicate-movies.md) first: that costs no quality and no GPU time.

## Related

- [Free up disk space on a Plex or Jellyfin server](free-up-disk-space.md)
- [NVIDIA driver/library version mismatch](../runbooks/nvidia-driver-mismatch.md)
