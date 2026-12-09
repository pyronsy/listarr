# Listarr

Connects to your Plex account, adds every library on your server, and keeps API keys for
the title databases (TMDB, OMDb for IMDb data, TVDB, Trakt). Single user, no login: run it on your
local network only.

## Run with Docker Compose

1. Copy `docker-compose.yml` and replace `YOUR_GITHUB_USERNAME` in the image name.
2. `docker compose up -d`, then open http://localhost:4747
3. Press **Sign in with Plex**, open the link, and approve Listarr on plex.tv.
4. If your account has one server, Listarr links it and adds all its libraries straight away. With
   several servers, pick one.

Update later with `docker compose pull && docker compose up -d`.

## What it does

- **Sign in with a Plex link.** No password is entered here. The token is saved in `./data/settings.json`
  (readable only by its owner) and is never shown on a page or placed in a URL.
- **All libraries, automatically.** Movies, TV, music and photo libraries are all added and counted.
  Movie and TV titles are copied into a local database with their IMDb, TMDB and TVDB IDs, and can be
  browsed with posters. New libraries appear on the next sync.
- **API keys.** Add keys on the API keys page. Each is checked against its service when you save it, and
  can be re-tested or removed later.
- **Sync.** Press **Sync now**, or set `SYNC_INTERVAL_MINUTES` for automatic syncs. If your server's address
  changes, Listarr asks plex.tv for the new one.

If Plex runs on the same machine as Docker, nothing special is needed: Listarr tries every address Plex
lists for the server and uses the first that answers.

## Publish your own image

1. Create a GitHub repo named `listarr` and push this code.
2. The workflow in `.github/workflows/docker.yml` builds and pushes `ghcr.io/<you>/listarr` on every push to
   `main` (tag `latest`) and on `v1.2.3` tags.
3. In GitHub, open Packages, then listarr, then Package settings, and set visibility to Public (or run
   `docker login ghcr.io` on the host if you keep it private).

## Local development

    pip install -r requirements.txt
    DATA_DIR=./data uvicorn app.main:app --reload --port 4747

## Settings

| Variable | Purpose |
|---|---|
| `SYNC_INTERVAL_MINUTES` | Automatic sync interval; `0` means manual only |
| `DATA_DIR` | Where settings and the database live (default `/data`) |

Keep the `./data` folder private and out of git: it holds your Plex token and API keys.
