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
- **Browse one, several or all libraries.** On any library page, tick the libraries you want and press Show,
  or tick **All libraries** to see every movie and show together, with a Library column.
- **Lists.** Create lists on the Lists page, or from any library page: tick titles, pick a list in the
  dropdown (or choose "+ Create new list…") and press Add. A title can be in several lists. Filter a library
  by one list, by "Not in any list", or by "Not in list: …", and tick **Hide titles in lists** to leave out everything that is in any of several lists, or its **Hide all in list** box to leave out every title that is in any list at all. Lists are kept in `./data` and survive syncs; they're tied to
  Plex's own title IDs, so if Plex rebuilds a library with new IDs, those entries show as "No longer on the
  server" and can be removed. Linking a different Plex server empties the lists but keeps their names.
- **Search.** The Search page looks up movies and TV shows in TMDB, IMDb (through OMDb), TVDB or Trakt,
  using the keys you saved. Tick results and add them to a list. A title that is already in Plex goes on the
  list as your library copy. One that isn't is kept in the local database as "Not in your library yet", and
  the next sync moves it into the same lists as a real title as soon as Plex has it (matched on IMDb, TMDB
  or TVDB ID). Searching needs at least one key; TMDB gives the best IDs for matching.
- **Sub-lists.** On the Lists page, pick a parent when you create a list, or open any list to add a sub-list or
  move it (Rename or move). Sub-lists show as "Parent / Child" in every dropdown. They keep their own titles;
  deleting a list moves its sub-lists up one level. On a list's page, tick titles and use **Add to sub-list**
  to copy them into one of its sub-lists (or a new one); they stay in the parent as well. A list that has sub-lists also gets a
  **Hide titles that are in sub-lists** checkbox, to see only what hasn't been sorted into a sub-list yet.
  The **Missing** tab lists every saved title that isn't in your library yet, with the lists it is on, a Request button for each, a **Request all** button at the top, and tick boxes to remove titles from all their lists.
  Click the **Title** or **Year** column heading on a list page to sort by it (click again to reverse); titles you don't have yet are sorted in with the rest.
- **Lists become Plex collections.** Each sync writes every list back to Plex as a collection (one per library the list has
  titles in, named after the list; a title in a sub-list is in both the sub-list's collection and every parent's), keeps it matching as titles are added, removed or the list is renamed or deleted, then reads
  it back from Plex to check it matches. Needs the account that owns the server; switch it off under Settings → Plex collections.
  Each list can also have its own poster (upload it on the list page), which is set as the collection's poster in Plex. Instead of uploading, paste a link to an image on the web: it is downloaded on each sync and sent to Plex whenever it changes. List names are unique across all levels.
- **Seerr.** On the API keys page, link Seerr (or Overseerr/Jellyseerr) with its address and API key. Then, on
  a list, use **Request ticked in Seerr** or **Request all not yet requested** to ask for the titles that
  aren't in your library yet. Titles are sent to Seerr by TMDB ID (looked up from IMDb/TVDB IDs if you've
  saved a TMDB key); TV shows are requested with all seasons. Requested titles are marked, and still join
  their lists automatically when they reach Plex.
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
