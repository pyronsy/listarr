"""Search the title databases (TMDB, OMDb/IMDb, TVDB, Trakt) with the keys saved on the API keys page."""
import re

import requests

from . import config, keys

TIMEOUT = 10
KINDS = ("movie", "show")
POSTER_HOSTS = ("image.tmdb.org", "m.media-amazon.com", "artworks.thetvdb.com", "thetvdb.com", "walter.trakt.tv")


class SearchError(Exception):
    """A short message that is safe to show on a page."""


def available() -> list:
    cfg = config.load()
    return [p for p in keys.PROVIDERS if cfg.get(p["field"])]


def _year(value):
    m = re.match(r"\s*(\d{4})", str(value or ""))
    return int(m.group(1)) if m else None


def _get(url, label, **kw):
    try:
        r = requests.get(url, timeout=TIMEOUT, **kw)
    except requests.RequestException:
        raise SearchError(f"Couldn't reach {label}.")
    if r.status_code in (401, 403):
        raise SearchError(f"{label} rejected the saved key. Check it on the API keys page.")
    if r.status_code == 429:
        raise SearchError(f"{label} says too many searches. Try again in a minute.")
    if r.status_code >= 400:
        raise SearchError(f"{label} returned an error ({r.status_code}).")
    try:
        return r.json()
    except ValueError:
        raise SearchError(f"{label} sent an unreadable answer.")


def _item(source, kind, title, year, overview="", poster="", imdb="", tmdb="", tvdb=""):
    return {"source": source, "kind": kind, "title": str(title or "")[:200], "year": _year(year),
            "overview": str(overview or "")[:1000], "poster": poster or "",
            "imdb_id": imdb or "", "tmdb_id": str(tmdb or ""), "tvdb_id": str(tvdb or "")}


# ---- one function per service ------------------------------------------------------------------

def _tmdb_auth(key):
    return ({"Authorization": f"Bearer {key}"}, {}) if key.startswith("eyJ") else ({}, {"api_key": key})


def tmdb_search(key, q, kind):
    headers, params = _tmdb_auth(key)
    out = []
    for k, path in (("movie", "movie"), ("show", "tv")):
        if kind in ("all", k):
            d = _get(f"{keys.TMDB_BASE}/search/{path}", "TMDB", params={**params, "query": q}, headers=headers)
            for r in (d.get("results") or [])[:10]:
                poster = f"https://image.tmdb.org/t/p/w185{r['poster_path']}" if r.get("poster_path") else ""
                out.append(_item("tmdb", k, r.get("title") or r.get("name"), r.get("release_date") or r.get("first_air_date"),
                                 r.get("overview"), poster, tmdb=r.get("id")))
    return out


def tmdb_external_ids(key, kind, tmdb_id):
    headers, params = _tmdb_auth(key)
    d = _get(f"{keys.TMDB_BASE}/{'tv' if kind == 'show' else 'movie'}/{tmdb_id}/external_ids", "TMDB",
             params=params, headers=headers)
    return {"imdb_id": d.get("imdb_id") or "", "tvdb_id": str(d.get("tvdb_id") or "")}


def omdb_search(key, q, kind):
    out = []
    for k, t in (("movie", "movie"), ("show", "series")):
        if kind in ("all", k):
            d = _get(keys.OMDB_BASE, "OMDb", params={"apikey": key, "s": q, "type": t})
            if d.get("Response") == "False":
                err = str(d.get("Error", "")).lower()
                if "invalid api key" in err:
                    raise SearchError("OMDb rejected the saved key. Check it on the API keys page.")
                continue  # "Movie not found!"
            for r in (d.get("Search") or [])[:10]:
                poster = r.get("Poster") if str(r.get("Poster", "")).startswith("https://") else ""
                out.append(_item("omdb", k, r.get("Title"), r.get("Year"), "", poster, imdb=r.get("imdbID")))
    return out


def tvdb_search(key, q, kind):
    pin = config.load().get("tvdb_pin", "")
    body = {"apikey": key, **({"pin": pin} if pin else {})}
    try:
        r = requests.post(f"{keys.TVDB_BASE}/login", json=body, timeout=TIMEOUT)
        token = r.json()["data"]["token"] if r.status_code == 200 else None
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise SearchError("Couldn't reach TVDB.")
    if not token:
        raise SearchError("TVDB rejected the saved key. Check it on the API keys page.")
    out = []
    for k, t in (("movie", "movie"), ("show", "series")):
        if kind in ("all", k):
            d = _get(f"{keys.TVDB_BASE}/search", "TVDB", params={"query": q, "type": t, "limit": 10},
                     headers={"Authorization": f"Bearer {token}"})
            for r in (d.get("data") or [])[:10]:
                ids = {str(x.get("sourceName", "")).lower(): str(x.get("id", "")) for x in (r.get("remote_ids") or [])}
                tmdb = next((v for n, v in ids.items() if "movie" in n and "db" in n), "")
                out.append(_item("tvdb", k, r.get("name") or r.get("title"), r.get("year") or r.get("first_air_time"),
                                 r.get("overview"), r.get("image_url") or r.get("thumbnail") or "",
                                 imdb=ids.get("imdb", ""), tmdb=tmdb, tvdb=r.get("tvdb_id") or r.get("id")))
    return out


def trakt_search(key, q, kind):
    types = {"all": "movie,show", "movie": "movie", "show": "show"}[kind]
    d = _get(f"{keys.TRAKT_BASE}/search/{types}", "Trakt", params={"query": q, "limit": 10, "extended": "full"},
             headers={"trakt-api-version": "2", "trakt-api-key": key})
    out = []
    for r in d if isinstance(d, list) else []:
        k = r.get("type")
        x = r.get(k) or {}
        ids = x.get("ids") or {}
        if k in KINDS:
            out.append(_item("trakt", k, x.get("title"), x.get("year"), x.get("overview"), "",
                             imdb=ids.get("imdb"), tmdb=ids.get("tmdb"), tvdb=ids.get("tvdb")))
    return out


_SEARCH = {"tmdb": tmdb_search, "omdb": omdb_search, "tvdb": tvdb_search, "trakt": trakt_search}


def run(source: str, q: str, kind: str) -> list:
    p = keys.BY_ID.get(source)
    key = config.load().get(p["field"]) if p else ""
    if not key:
        raise SearchError("Add a key for that service on the API keys page first.")
    return _SEARCH[source](key, q, kind if kind in KINDS else "all")


# ---- what the form sends back is checked before it is stored ---------------------------------------

def clean_item(raw) -> dict | None:
    if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
        return None
    title = " ".join(str(raw.get("title", "")).split())[:200]
    imdb = str(raw.get("imdb_id", ""))
    tmdb, tvdb = str(raw.get("tmdb_id", "")), str(raw.get("tvdb_id", ""))
    imdb = imdb if re.fullmatch(r"tt\d{1,10}", imdb) else ""
    tmdb = tmdb if re.fullmatch(r"\d{1,10}", tmdb) else ""
    tvdb = tvdb if re.fullmatch(r"\d{1,10}", tvdb) else ""
    poster = str(raw.get("poster", ""))
    host = poster.split("/")[2] if poster.startswith("https://") and poster.count("/") >= 3 else ""
    year = raw.get("year")
    return None if not (title and (imdb or tmdb or tvdb)) else {
        "kind": raw["kind"], "title": title,
        "year": year if isinstance(year, int) and 1800 <= year <= 2200 else None,
        "overview": " ".join(str(raw.get("overview", "")).split())[:1000],
        "poster": poster[:500] if host in POSTER_HOSTS else "",
        "imdb_id": imdb, "tmdb_id": tmdb, "tvdb_id": tvdb,
        "source": raw.get("source") if raw.get("source") in keys.BY_ID else "",
    }


def enrich(item: dict) -> dict:
    """Fill in missing IDs where it's cheap, so the title can be recognised when it reaches Plex. Best effort."""
    key = config.load().get("tmdb_key")
    if key and item["tmdb_id"] and not (item["imdb_id"] and (item["tvdb_id"] or item["kind"] == "movie")):
        try:
            ids = tmdb_external_ids(key, item["kind"], item["tmdb_id"])
            item = {**item, **{k: v for k, v in ids.items() if v and not item[k]}}
        except SearchError:
            pass
    return item


def find_tmdb(key: str, kind: str, imdb_id: str = "", tvdb_id: str = "") -> str:
    """The TMDB id for a title known only by its IMDb or TVDB id ('' if TMDB doesn't know it). Seerr needs TMDB ids."""
    headers, params = _tmdb_auth(key)
    for ext_id, source in ((imdb_id, "imdb_id"), (tvdb_id, "tvdb_id")):
        if not ext_id:
            continue
        try:
            d = _get(f"{keys.TMDB_BASE}/find/{ext_id}", "TMDB", params={**params, "external_source": source}, headers=headers)
        except SearchError:
            continue
        hits = d.get("tv_results" if kind == "show" else "movie_results") or []
        if hits and hits[0].get("id"):
            return str(hits[0]["id"])
    return ""
