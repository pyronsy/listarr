"""API keys for the title databases, and a quick check that a key actually works."""
import requests

TMDB_BASE = "https://api.themoviedb.org/3"
OMDB_BASE = "https://www.omdbapi.com/"
TVDB_BASE = "https://api4.thetvdb.com/v4"
TRAKT_BASE = "https://api.trakt.tv"
TIMEOUT = 10

PROVIDERS = (
    {"id": "tmdb", "label": "TMDB", "field": "tmdb_key", "pin_field": "",
     "help": "https://www.themoviedb.org/settings/api", "hint": "API key, or the v4 read access token"},
    {"id": "omdb", "label": "OMDb (IMDb data)", "field": "omdb_key", "pin_field": "",
     "help": "https://www.omdbapi.com/apikey.aspx",
     "hint": "IMDb has no free public search, so IMDb data comes through OMDb"},
    {"id": "tvdb", "label": "TVDB", "field": "tvdb_key", "pin_field": "tvdb_pin",
     "help": "https://thetvdb.com/api-information", "hint": "v4 API key (add the PIN only if your key needs one)"},
    {"id": "trakt", "label": "Trakt", "field": "trakt_key", "pin_field": "",
     "help": "https://trakt.tv/oauth/applications", "hint": "Client ID"},
)
BY_ID = {p["id"]: p for p in PROVIDERS}


def _status(code: int) -> str:
    if code == 200:
        return "ok"
    if code in (400, 401, 403, 404):
        return "rejected"
    return "unreachable"


def _tmdb(key, pin):
    headers, params = {}, {}
    if key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"
    else:
        params["api_key"] = key
    r = requests.get(f"{TMDB_BASE}/authentication", params=params, headers=headers, timeout=TIMEOUT)
    return _status(r.status_code)


def _omdb(key, pin):
    r = requests.get(OMDB_BASE, params={"apikey": key, "i": "tt0133093"}, timeout=TIMEOUT)
    if r.status_code in (401, 403):
        return "rejected"
    try:
        d = r.json()
    except ValueError:
        return "unreachable"
    if d.get("Response") == "True":
        return "ok"
    error = str(d.get("Error", "")).lower()
    return "rejected" if "key" in error and "limit" not in error else "unreachable"


def _tvdb(key, pin):
    body = {"apikey": key}
    if pin:
        body["pin"] = pin
    r = requests.post(f"{TVDB_BASE}/login", json=body, timeout=TIMEOUT)
    return _status(r.status_code)


def _trakt(key, pin):
    r = requests.get(f"{TRAKT_BASE}/movies/trending", params={"limit": 1},
                     headers={"trakt-api-version": "2", "trakt-api-key": key}, timeout=TIMEOUT)
    return _status(r.status_code)


_TESTS = {"tmdb": _tmdb, "omdb": _omdb, "tvdb": _tvdb, "trakt": _trakt}


def test(provider_id: str, key: str, pin: str = "") -> str:
    """'ok', 'rejected' (the service said no) or 'unreachable' (couldn't get an answer)."""
    try:
        return _TESTS[provider_id](key, pin)
    except (requests.RequestException, ValueError):
        return "unreachable"
