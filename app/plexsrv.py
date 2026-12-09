"""Talk to a Plex Media Server: libraries, titles and poster images."""
import requests

from .plextv import headers

PAGE = 200
TIMEOUT = 30


def _get(url: str, token: str, client_id: str, path: str, params=None, extra=None):
    h = headers(client_id, token)
    h.update(extra or {})
    r = requests.get(url.rstrip("/") + path, params=params, headers=h, timeout=TIMEOUT)
    r.raise_for_status()
    return r


def libraries(url: str, token: str, client_id: str) -> list:
    """Every library on the server, whatever its type."""
    d = _get(url, token, client_id, "/library/sections").json().get("MediaContainer", {})
    return [
        {"key": str(x["key"]), "title": x.get("title") or f"Library {x['key']}", "type": x.get("type") or "other"}
        for x in d.get("Directory") or []
    ]


def count(url: str, token: str, client_id: str, key: str) -> int:
    d = _get(url, token, client_id, f"/library/sections/{key}/all",
             extra={"X-Plex-Container-Start": "0", "X-Plex-Container-Size": "0"}).json().get("MediaContainer", {})
    return int(d.get("totalSize") or 0)


def _guids(meta: dict) -> dict:
    out = {"imdb": "", "tmdb": "", "tvdb": ""}
    for g in meta.get("Guid") or []:
        scheme, _, value = str(g.get("id", "")).partition("://")
        if scheme in out and value:
            out[scheme] = value
    return out


def titles(url: str, token: str, client_id: str, key: str, progress=None) -> list:
    """All movies or shows in a library, read a page at a time."""
    items, start = [], 0
    while True:
        d = _get(
            url, token, client_id, f"/library/sections/{key}/all", params={"includeGuids": 1},
            extra={"X-Plex-Container-Start": str(start), "X-Plex-Container-Size": str(PAGE)},
        ).json().get("MediaContainer", {})
        batch = d.get("Metadata") or []
        total = int(d.get("totalSize", d.get("size", len(batch))) or 0)
        for m in batch:
            g = _guids(m)
            year = m.get("year")
            items.append({
                "rating_key": str(m.get("ratingKey")),
                "title": m.get("title") or "Untitled",
                "year": year if isinstance(year, int) else None,
                "kind": m.get("type") or "",
                "thumb": m.get("thumb") or "",
                "added_at": m.get("addedAt") if isinstance(m.get("addedAt"), int) else None,
                "imdb_id": g["imdb"], "tmdb_id": g["tmdb"], "tvdb_id": g["tvdb"],
            })
        start += len(batch)
        if progress:
            progress(len(items), total)
        if not batch or start >= total:
            return items


def poster(url: str, token: str, client_id: str, thumb: str, width: int):
    """Poster bytes, fetched here so the Plex token never reaches the browser."""
    r = _get(url, token, client_id, "/photo/:/transcode",
             params={"width": width, "height": int(width * 1.5), "minSize": 1, "upscale": 0, "url": thumb})
    ctype = r.headers.get("Content-Type", "")
    return (r.content, ctype) if ctype.startswith("image/") else (None, None)
