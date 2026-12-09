"""Sign in with Plex (the PIN link flow) and find the servers on the account."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import requests

BASE = "https://plex.tv"
AUTH_APP = "https://app.plex.tv/auth"
PRODUCT = "Listarr"
TIMEOUT = 15
PIN_LIFETIME = 900  # seconds; Plex expires the link after about 15 minutes

_pending: dict = {}
_lock = threading.Lock()


def headers(client_id: str, token: str = "") -> dict:
    h = {
        "Accept": "application/json",
        "X-Plex-Product": PRODUCT,
        "X-Plex-Client-Identifier": client_id,
        "X-Plex-Device-Name": PRODUCT,
        "X-Plex-Platform": "Web",
    }
    if token:
        h["X-Plex-Token"] = token  # sent as a header so it never lands in a URL or an error message
    return h


def auth_url(client_id: str, code: str) -> str:
    query = urlencode({"clientID": client_id, "code": code, "context[device][product]": PRODUCT})
    return f"{AUTH_APP}#?{query}"


def start_login(client_id: str) -> str:
    """Ask Plex for a sign-in link. The person opens it, approves Listarr, and poll_login() sees the result."""
    r = requests.post(f"{BASE}/api/v2/pins", params={"strong": "true"}, headers=headers(client_id), timeout=TIMEOUT)
    r.raise_for_status()
    d = r.json()
    with _lock:
        _pending.clear()
        _pending.update(id=d["id"], code=d["code"], client_id=client_id, started=time.time())
    return auth_url(client_id, d["code"])


def pending_url():
    with _lock:
        if not _pending:
            return None
        return auth_url(_pending["client_id"], _pending["code"])


def cancel_login():
    with _lock:
        _pending.clear()


def poll_login():
    """Returns (state, token): state is 'none', 'pending', 'expired' or 'done'."""
    with _lock:
        p = dict(_pending)
    if not p:
        return "none", None
    if time.time() - p["started"] > PIN_LIFETIME:
        cancel_login()
        return "expired", None
    try:
        r = requests.get(f"{BASE}/api/v2/pins/{p['id']}", headers=headers(p["client_id"]), timeout=TIMEOUT)
    except requests.RequestException:
        return "pending", None  # a hiccup; the page asks again in a couple of seconds
    if r.status_code == 404:
        cancel_login()
        return "expired", None
    if r.status_code != 200:
        return "pending", None
    token = r.json().get("authToken")
    if token:
        cancel_login()
        return "done", token
    return "pending", None


def username(token: str, client_id: str) -> str:
    try:
        r = requests.get(f"{BASE}/api/v2/user", headers=headers(client_id, token), timeout=TIMEOUT)
        d = r.json() if r.status_code == 200 else {}
        return str(d.get("username") or d.get("title") or "")
    except (requests.RequestException, ValueError):
        return ""


def servers(token: str, client_id: str) -> list:
    """Every Plex Media Server on the account (your own and ones shared with you)."""
    r = requests.get(
        f"{BASE}/api/v2/resources",
        params={"includeHttps": 1, "includeRelay": 1, "includeIPv6": 0},
        headers=headers(client_id, token), timeout=TIMEOUT,
    )
    r.raise_for_status()
    found = []
    for d in r.json():
        if "server" not in (d.get("provides") or ""):
            continue
        found.append({
            "id": d.get("clientIdentifier") or d.get("name"),
            "name": d.get("name") or "Plex server",
            "owned": bool(d.get("owned")),
            "token": d.get("accessToken") or token,  # shared servers have their own access token
            "connections": d.get("connections") or [],
        })
    found.sort(key=lambda s: (not s["owned"], s["name"].lower()))
    return found


def _rank(c: dict):
    # direct before relay, local network before remote, and encrypted when it has to cross the internet
    return (bool(c.get("relay")), not c.get("local"), (c.get("protocol") != "https") if not c.get("local") else False)


def reachable(uri: str, token: str, client_id: str) -> bool:
    try:
        r = requests.get(uri.rstrip("/") + "/library/sections", headers=headers(client_id, token), timeout=5)
        return r.status_code == 200
    except requests.RequestException:
        return False


def pick_connection(connections: list, token: str, client_id: str):
    """Try every address Plex lists for the server and return the best one that answers."""
    uris = [c["uri"] for c in sorted(connections, key=_rank) if c.get("uri")]
    if not uris:
        return None
    with ThreadPoolExecutor(max_workers=min(8, len(uris))) as ex:
        results = list(ex.map(lambda u: reachable(u, token, client_id), uris))
    for uri, ok in zip(uris, results):
        if ok:
            return uri.rstrip("/")
    return None
