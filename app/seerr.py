"""Link Listarr to Seerr (or Overseerr/Jellyseerr) and request titles through its API."""
from urllib.parse import urlparse

import requests

from . import config

TIMEOUT = 15


def normalize(url: str) -> str:
    """http(s) base address without a trailing slash or /api/v1. '' if it isn't a usable address."""
    url = str(url or "").strip()
    if url and "://" not in url:
        url = "http://" + url
    p = urlparse(url)
    try:
        p.port  # raises for a port that isn't a number
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        return ""
    path = p.path.rstrip("/")
    if path.endswith("/api/v1"):
        path = path[: -len("/api/v1")]
    return f"{p.scheme}://{p.netloc}{path}"


def linked() -> bool:
    cfg = config.load()
    return bool(cfg.get("seerr_url") and cfg.get("seerr_key"))


def _headers(key: str) -> dict:
    return {"X-Api-Key": key, "Accept": "application/json"}


def test(url: str, key: str) -> str:
    """'ok', 'rejected' (Seerr refused the key) or 'unreachable' (no usable answer from that address)."""
    try:
        r = requests.get(f"{url}/api/v1/settings/about", headers=_headers(key), timeout=TIMEOUT)
    except requests.RequestException:
        return "unreachable"
    if r.status_code == 200:
        return "ok"
    return "rejected" if r.status_code in (401, 403) else "unreachable"


def request_title(url: str, key: str, kind: str, tmdb_id) -> str:
    """Ask Seerr for a title. Returns requested, already, quota, denied, badkey, notfound, unreachable or failed."""
    body = {"mediaType": "tv" if kind == "show" else "movie", "mediaId": int(tmdb_id)}
    if kind == "show":
        body["seasons"] = "all"
    try:
        r = requests.post(f"{url}/api/v1/request", json=body, headers=_headers(key), timeout=TIMEOUT)
    except requests.RequestException:
        return "unreachable"
    if r.status_code in (200, 201, 202):
        return "requested"
    if r.status_code == 409:
        return "already"
    if r.status_code == 401:
        return "badkey"
    if r.status_code == 403:
        try:
            said = str(r.json().get("message", "")).lower()
        except (ValueError, AttributeError):
            said = ""
        return "quota" if "quota" in said else "denied"
    if r.status_code == 404:
        return "notfound"
    return "failed"
