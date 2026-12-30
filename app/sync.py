"""Link a Plex server and copy its libraries and titles into the local database."""
import re
import threading
from datetime import datetime

from . import config, plex_collections, plexsrv, plextv, store

BROWSABLE = ("movie", "show")  # libraries whose titles are copied; every other type is still added and counted

state = {"running": False, "message": "", "error": None, "warnings": [], "matched": 0, "collections": ""}
_lock = threading.Lock()


def scrub(msg) -> str:
    """Never let a token appear in text that is shown on a page."""
    msg = re.sub(r"(X-Plex-Token=)[^&\s'\"]+", r"\1***", str(msg))
    cfg = config.load()
    for k in ("plex_token", "plex_server_token"):
        if cfg.get(k):
            msg = msg.replace(cfg[k], "***")
    return msg


def snapshot() -> dict:
    with _lock:
        return {**state, "warnings": list(state["warnings"])}


def link_server(server: dict) -> bool:
    """Find an address that works for this server and remember it. False if none answers."""
    url = plextv.pick_connection(server["connections"], server["token"], config.client_id())
    if not url:
        return False
    cfg = config.load()
    if cfg.get("plex_server_id") != server["id"]:
        store.clear_all()  # a different server: don't mix its libraries with the old ones
    if cfg.get("lists_server_id") not in (None, server["id"]):
        store.clear_memberships()  # list contents point at the old server's titles; the lists themselves stay
    config.update(lists_server_id=server["id"])
    config.update(plex_server_id=server["id"], plex_server_name=server["name"],
                  plex_url=url, plex_server_token=server["token"])
    return True


def ensure_connection():
    """The saved address if it still answers; otherwise ask plex.tv where the server is now."""
    cfg, cid = config.load(), config.client_id()
    url, token = cfg.get("plex_url"), cfg.get("plex_server_token") or cfg.get("plex_token")
    if not (url and token):
        raise RuntimeError("No Plex server is linked yet.")
    if plextv.reachable(url, token, cid):
        return url, token
    for s in plextv.servers(cfg["plex_token"], cid):
        if s["id"] == cfg.get("plex_server_id") and link_server(s):
            c = config.load()
            return c["plex_url"], c["plex_server_token"]
    raise RuntimeError("Can't reach your Plex server. Check that it's running and reachable from this container.")


def _say(message: str):
    with _lock:
        state["message"] = message


def _run():
    warnings, matched, coll = [], 0, ""
    try:
        cid = config.client_id()
        _say("Connecting to Plex")
        url, token = ensure_connection()
        _say("Finding libraries")
        libs = plexsrv.libraries(url, token, cid)
        store.drop_missing([lib["key"] for lib in libs])
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        for n, lib in enumerate(libs):
            label = f"{lib['title']} ({n + 1} of {len(libs)})"
            try:
                if lib["type"] in BROWSABLE:
                    _say(f"Reading {label}")
                    items = plexsrv.titles(url, token, cid, lib["key"],
                                           lambda done, total, label=label: _say(f"Reading {label}: {done} of {total}"))
                    store.save_library(lib, n, items=items, stamp=stamp)
                else:
                    store.save_library(lib, n, count=plexsrv.count(url, token, cid, lib["key"]), stamp=stamp)
            except Exception as e:  # one unreadable library shouldn't stop the others
                store.save_library(lib, n, stamp=stamp)
                warnings.append(f"{lib['title']}: {scrub(e)}")
        matched = store.reconcile()  # wanted titles that have now arrived join their lists as real titles
        if config.load().get("push_collections", True):
            _say("Updating Plex collections")
            try:
                res = plex_collections.push(url, token, cid, [l for l in libs if l["type"] in BROWSABLE], scrub)
                coll = plex_collections.summary(res)
                warnings += res["problems"]
            except Exception as e:  # the titles are saved; only the collections step failed
                warnings.append(f"Plex collections weren't updated: {scrub(e)}")
        config.update(last_sync=stamp)
        with _lock:
            state["error"] = None
    except Exception as e:
        with _lock:
            state["error"] = scrub(e)
    finally:
        with _lock:
            state.update(running=False, message="", warnings=warnings, matched=matched, collections=coll)


def start() -> bool:
    """Start a sync in the background. False if one is already running."""
    with _lock:
        if state["running"]:
            return False
        state.update(running=True, error=None, warnings=[], message="Starting")
    threading.Thread(target=_run, daemon=True).start()
    return True
