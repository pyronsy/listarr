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


# ---- collections (writes to Plex) ---------------------------------------------------------------------

PLEX_TYPE = {"movie": 1, "show": 2}
CHUNK = 100


def _send(method: str, url: str, token: str, client_id: str, path: str, params=None):
    r = requests.request(method, url.rstrip("/") + path, params=params, headers=headers(client_id, token), timeout=TIMEOUT)
    r.raise_for_status()
    return r


def machine_id(url: str, token: str, client_id: str) -> str:
    d = _get(url, token, client_id, "/").json().get("MediaContainer", {})
    return str(d.get("machineIdentifier") or "")


def collections(url: str, token: str, client_id: str, key: str) -> list:
    """Collections in one library: [{id, title}]."""
    d = _get(url, token, client_id, f"/library/sections/{key}/collections").json().get("MediaContainer", {})
    return [{"id": str(m["ratingKey"]), "title": m.get("title") or ""} for m in d.get("Metadata") or [] if m.get("ratingKey")]


def collection_members(url: str, token: str, client_id: str, ckey: str) -> set:
    out, start = set(), 0
    while True:
        d = _get(url, token, client_id, f"/library/collections/{ckey}/children",
                 extra={"X-Plex-Container-Start": str(start), "X-Plex-Container-Size": str(PAGE)}).json().get("MediaContainer", {})
        batch = d.get("Metadata") or []
        out |= {str(m["ratingKey"]) for m in batch if m.get("ratingKey")}
        start += len(batch)
        if not batch or start >= int(d.get("totalSize", d.get("size", 0)) or 0):
            return out


def _uri(machine: str, rating_keys) -> str:
    return f"server://{machine}/com.plexapp.plugins.library/library/metadata/" + ",".join(rating_keys)


def create_collection(url, token, client_id, machine, key, kind, title, rating_keys) -> str:
    """Make a collection holding the first titles; returns its id."""
    rating_keys = list(rating_keys)
    r = _send("POST", url, token, client_id, "/library/collections",
              {"type": PLEX_TYPE[kind], "title": title, "smart": 0, "sectionId": key, "uri": _uri(machine, rating_keys[:CHUNK])})
    meta = (r.json().get("MediaContainer", {}).get("Metadata") or [{}])[0]
    if not meta.get("ratingKey"):
        raise RuntimeError("Plex didn't say which collection it created")
    ckey = str(meta["ratingKey"])
    add_items(url, token, client_id, machine, ckey, rating_keys[CHUNK:])
    return ckey


def add_items(url, token, client_id, machine, ckey, rating_keys):
    rating_keys = list(rating_keys)
    for i in range(0, len(rating_keys), CHUNK):
        _send("PUT", url, token, client_id, f"/library/collections/{ckey}/items", {"uri": _uri(machine, rating_keys[i:i + CHUNK])})


def remove_item(url, token, client_id, ckey, rating_key):
    _send("DELETE", url, token, client_id, f"/library/collections/{ckey}/items/{rating_key}")


def delete_collection(url, token, client_id, ckey):
    _send("DELETE", url, token, client_id, f"/library/collections/{ckey}")


def rename_collection(url, token, client_id, key, ckey, title):
    _send("PUT", url, token, client_id, f"/library/sections/{key}/all",
          {"type": 18, "id": ckey, "title.value": title, "title.locked": 1})


def upload_poster(url, token, client_id, ckey, data: bytes, mime: str):
    """Set the collection's poster to this image and make it the chosen one."""
    h = headers(client_id, token)
    h["Content-Type"] = mime
    r = requests.post(url.rstrip("/") + f"/library/metadata/{ckey}/posters", data=data, headers=h, timeout=TIMEOUT * 2)
    r.raise_for_status()
