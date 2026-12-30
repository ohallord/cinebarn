---
title: "Quick start: install, sign in and run a library scan"
description: Install Cinebarn from a clone or Docker, sign in, connect Radarr and Sonarr, and run your first library scan.
---

# Quick start

This page gets a working portal on `http://localhost:8088`. [Installation](INSTALL.md) covers systemd, Docker and Kubernetes.

## Requirements

- Python 3.11 or newer, ffmpeg (for `ffprobe`), and git. Or Docker.
- A folder of movies or TV shows to scan. Radarr, Sonarr and a media server are optional.

## Option 1: from a clone

```bash
git clone https://github.com/ohallord/cinebarn.git
cd cinebarn
./setup.sh
```

`setup.sh` creates a virtualenv, installs dependencies, and writes `.env` with a random `JWT_SECRET` and an admin password. The password is printed once, so save it. Then start the portal:

```bash
source .venv/bin/activate
set -a && source .env && set +a
python3 main.py serve
```

## Option 2: Docker

```bash
docker build -t media-manager .
docker run -d --name media-manager -p 8088:8088 \
  -e JWT_SECRET="$(openssl rand -hex 32)" \
  -e INITIAL_ADMIN_PASSWORD="$(openssl rand -base64 18)" \
  -e DB_PATH=/config/media.db -v media-manager-config:/config \
  -e MEDIA_DIRECTORIES=/media/Movies,/media/TvShows \
  -v /path/to/movies:/media/Movies -v /path/to/tv:/media/TvShows \
  media-manager
```

Read the generated password back with `docker inspect media-manager` if you did not note it.

## First login

1. Open `http://localhost:8088` and sign in as `admin` with the password from setup.
2. The app asks you to change the password. There is no default password: if `INITIAL_ADMIN_PASSWORD` is unset, no admin account exists.
3. Open **Admin → Paths** and add the folders to scan, or set `MEDIA_DIRECTORIES` before you start.
4. Press **Rescan Library** on the Library page (admins only), or run `python3 main.py scan`.
5. Open **Admin → Setup** and [connect your services](admin-guide/connecting-services.md).

Every integration is optional. A section that has no service behind it shows a "not configured" message.

## What next

- Invite family: create accounts under **Admin → Users**.
- Let the watcher file new downloads: [verified file mover](admin-guide/file-mover.md).
- Find the files you can delete: [duplicates and cleanup](admin-guide/duplicates-and-cleanup.md).
