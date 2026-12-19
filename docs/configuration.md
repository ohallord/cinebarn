---
title: Configuration reference
description: Every Media Manager environment variable, the SOURCE_DIRECTORIES format for the watcher, and which settings live in the admin UI instead.
---

# Configuration

Media Manager reads environment variables at start-up. `./setup.sh` writes a `.env` file from [`.env.example`](https://github.com/ohallord/media-manager/blob/main/.env.example). The source of truth is `media_manager/config.py`.

Only `INITIAL_ADMIN_PASSWORD` is needed for a working local instance. Everything else has a default.

## Core settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `WEB_HOST` / `WEB_PORT` | `0.0.0.0` / `8088` | Bind address and port |
| `JWT_SECRET` | random, saved next to the database | Signs session tokens. Set it explicitly for several replicas or Helm installs |
| `INITIAL_ADMIN_USER` | `admin` | Bootstrap admin name |
| `INITIAL_ADMIN_PASSWORD` | none | One-time admin password. Unset means no admin is created |
| `MEDIA_DIRECTORIES` | example paths | Comma-separated folders to scan and search |
| `SOURCE_DIRECTORIES` | example paths | JSON array for the watcher, see below |
| `COOKIE_SECURE` | `auto` | `auto` marks the cookie `Secure` over HTTPS; `true` and `false` force it |
| `JWT_EXPIRATION_HOURS` | `720` | Session lifetime |
| `PLAYBACK_SYNC_INTERVAL_HOURS` | `6` | How often play counts sync |

## Database

SQLite is the default (`DB_PATH`). To use Postgres, set `USE_POSTGRES=true` and `POSTGRES_URI` to an async SQLAlchemy URI. The portal is the only process that writes to the database, so SQLite supports one portal replica.

## Passkeys

Set `RP_ID` to the domain you serve the portal from (default `localhost`) and `RP_NAME` to the display name. Passkeys only work when `RP_ID` matches the site.

## Watcher folders

```bash
export SOURCE_DIRECTORIES='[
  {"from_dir": "/downloads/movies", "to_dir": "/mnt/Movies", "type": "movie"},
  {"from_dir": "/downloads/tv", "to_dir": "/mnt/TvShows", "type": "tv"}
]'
```

The defaults are examples. Set this for your layout or the watcher logs a warning and does nothing.

## Settings that live in the admin UI

Radarr, Sonarr, SABnzbd, Syncthing, TMDb, Fanart.tv, SMTP, and Plex, Emby and Jellyfin are stored in the database under **Admin → Setup**, not in environment variables. Credentials are stored encrypted. See [connecting services](admin-guide/connecting-services.md).

The full table, including the watcher heartbeat token and the transcoder variables, is in [Installation](INSTALL.md#configuration-reference).
