import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import requests
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from . import config, keys, plexsrv, plextv, store, sync

BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))
SYNC_MINUTES = int(os.getenv("SYNC_INTERVAL_MINUTES", "0") or 0)
PAGE_SIZE = 60
VERSION = "2.0.1"
TYPE_NAMES = {"movie": "Movies", "show": "TV shows", "artist": "Music", "photo": "Photos"}


def go(url: str):
    return RedirectResponse(url, status_code=303)


def render(request, name: str, **ctx):
    return templates.TemplateResponse(request, name, {"version": VERSION, **ctx})


async def origin_check(request, call_next):
    """Refuse form posts that come from another website."""
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin:
            allowed = {request.headers.get("host"), request.headers.get("x-forwarded-host")}
            if urlparse(origin).netloc not in allowed:
                return Response("Cross-site request refused", status_code=403)
    return await call_next(request)


# ---- Home: connect Plex, choose a server, see libraries ---------------------------------

NOTES = {
    "plextv_down": "Couldn't reach plex.tv. Check the internet connection and try again.",
    "unreachable": "Couldn't reach that server from here. Check that it's running and that this container can reach it.",
    "server_gone": "That server isn't on your Plex account any more.",
}


async def home(request):
    cfg = config.load()
    token = cfg.get("plex_token")
    ctx = {
        "signed_in": bool(token),
        "user": cfg.get("plex_user", ""),
        "linked": bool(cfg.get("plex_url")),
        "server_name": cfg.get("plex_server_name", ""),
        "servers": [],
        "libraries": store.libraries(),
        "sync": sync.snapshot(),
        "last_sync": cfg.get("last_sync", ""),
        "note": NOTES.get(request.query_params.get("note", ""), ""),
        "type_names": TYPE_NAMES,
        "browsable": sync.BROWSABLE,
    }
    if token and not ctx["linked"]:
        try:
            ctx["servers"] = await asyncio.to_thread(plextv.servers, token, config.client_id())
        except requests.RequestException:
            ctx["note"] = NOTES["plextv_down"]
    return render(request, "home.html", **ctx)


async def plex_signin(request):
    try:
        await asyncio.to_thread(plextv.start_login, config.client_id())
    except (requests.RequestException, KeyError, ValueError):
        return go("/?note=plextv_down")
    return go("/plex/waiting")


async def plex_waiting(request):
    url = plextv.pending_url()
    if not url:
        return go("/")
    return render(request, "waiting.html", auth_url=url)


def _finish_signin(token: str):
    cid = config.client_id()
    config.update(plex_token=token, plex_user=plextv.username(token, cid))
    try:
        found = plextv.servers(token, cid)
    except requests.RequestException:
        return  # signed in; the home page will offer the server list
    if len(found) == 1 and sync.link_server(found[0]):
        sync.start()  # one server: link it and add every library straight away


async def plex_status(request):
    state, token = await asyncio.to_thread(plextv.poll_login)
    if state == "done":
        await asyncio.to_thread(_finish_signin, token)
    return JSONResponse({"state": state})


async def plex_cancel(request):
    plextv.cancel_login()
    return go("/")


async def plex_server(request):
    form = await request.form()
    cfg, cid = config.load(), config.client_id()
    if not cfg.get("plex_token"):
        return go("/")
    try:
        found = await asyncio.to_thread(plextv.servers, cfg["plex_token"], cid)
    except requests.RequestException:
        return go("/?note=plextv_down")
    chosen = next((s for s in found if s["id"] == form.get("server")), None)
    if chosen is None:
        return go("/?note=server_gone")
    if not await asyncio.to_thread(sync.link_server, chosen):
        return go("/?note=unreachable")
    sync.start()
    return go("/")


async def plex_change_server(request):
    config.remove("plex_server_id", "plex_server_name", "plex_url", "plex_server_token", "last_sync")
    store.clear_all()
    return go("/")


async def plex_signout(request):
    plextv.cancel_login()
    config.remove("plex_token", "plex_user", "plex_server_id", "plex_server_name",
                  "plex_url", "plex_server_token", "last_sync")
    store.clear_all()
    return go("/")


async def sync_now(request):
    if config.load().get("plex_url"):
        sync.start()
    return go("/")


async def sync_status(request):
    return JSONResponse(sync.snapshot())


# ---- Browse a library -----------------------------------------------------------------------

async def library_page(request):
    key = request.path_params["key"]
    lib = store.library(key)
    if not lib or lib["type"] not in sync.BROWSABLE:
        return go("/")
    q = request.query_params.get("q", "").strip()[:100]
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1
    total = store.count_titles(key, q)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(page, pages)
    rows = store.titles(key, q, (page - 1) * PAGE_SIZE, PAGE_SIZE)
    return render(request, "library.html", lib=lib, rows=rows, q=q, page=page, pages=pages, total=total)


async def poster(request):
    cfg = config.load()
    thumb = store.thumb_for(str(request.path_params["rating_key"]))
    url, token = cfg.get("plex_url"), cfg.get("plex_server_token") or cfg.get("plex_token")
    if not (thumb and url and token):
        return Response(status_code=404)
    try:
        width = max(60, min(int(request.query_params.get("w", "120")), 500))
    except ValueError:
        width = 120
    try:
        body, ctype = await asyncio.to_thread(plexsrv.poster, url, token, config.client_id(), thumb, width)
    except requests.RequestException:
        return Response(status_code=502)
    if not body:
        return Response(status_code=404)
    return Response(body, media_type=ctype, headers={"Cache-Control": "private, max-age=86400"})


# ---- Settings: API keys -----------------------------------------------------------------------

RESULT_TEXT = {
    ("saved", "ok"): "{label}: the key works and is saved.",
    ("saved", "unreachable"): "{label}: saved, but {label} couldn't be reached to check it.",
    ("saved", "rejected"): "{label} rejected that key, so it wasn't saved.",
    ("tested", "ok"): "{label}: the saved key works.",
    ("tested", "unreachable"): "{label}: couldn't reach the service to check the key.",
    ("tested", "rejected"): "{label} rejected the saved key.",
    ("removed", "ok"): "{label}: key removed.",
}


async def settings_page(request):
    cfg = config.load()
    q = request.query_params
    provider = keys.BY_ID.get(q.get("provider", ""))
    text = RESULT_TEXT.get((q.get("action", ""), q.get("result", "")))
    note = text.format(label=provider["label"]) if provider and text else ""
    note_bad = q.get("result") == "rejected"
    providers = [{**p, "saved": bool(cfg.get(p["field"])), "pin_saved": bool(p["pin_field"] and cfg.get(p["pin_field"]))}
                 for p in keys.PROVIDERS]
    return render(request, "settings.html", providers=providers, note=note, note_bad=note_bad)


async def key_save(request):
    p = keys.BY_ID.get(request.path_params["provider"])
    if p is None:
        return Response(status_code=404)
    form = await request.form()
    key, pin = str(form.get("key", "")).strip(), str(form.get("pin", "")).strip()
    if not key:
        return go("/settings")
    cfg = config.load()
    result = await asyncio.to_thread(keys.test, p["id"], key, pin or cfg.get(p["pin_field"], ""))
    if result != "rejected":
        values = {p["field"]: key}
        if p["pin_field"] and pin:
            values[p["pin_field"]] = pin
        config.update(**values)
    return go(f"/settings?provider={p['id']}&action=saved&result={result}#keys")


async def key_test(request):
    p = keys.BY_ID.get(request.path_params["provider"])
    if p is None:
        return Response(status_code=404)
    cfg = config.load()
    if not cfg.get(p["field"]):
        return go("/settings")
    result = await asyncio.to_thread(keys.test, p["id"], cfg[p["field"]], cfg.get(p["pin_field"], ""))
    return go(f"/settings?provider={p['id']}&action=tested&result={result}#keys")


async def key_remove(request):
    p = keys.BY_ID.get(request.path_params["provider"])
    if p is None:
        return Response(status_code=404)
    config.remove(p["field"], *([p["pin_field"]] if p["pin_field"] else []))
    return go(f"/settings?provider={p['id']}&action=removed&result=ok#keys")


async def health(request):
    return JSONResponse({"status": "ok"})


# ---- App ----------------------------------------------------------------------------------------

async def scheduler():
    while True:
        await asyncio.sleep(SYNC_MINUTES * 60)
        if config.load().get("plex_url"):
            sync.start()


@asynccontextmanager
async def lifespan(app):
    store.init()
    if config.load().get("plex_url") and not store.libraries():
        sync.start()
    task = asyncio.create_task(scheduler()) if SYNC_MINUTES > 0 else None
    yield
    if task:
        task.cancel()


P = ["POST"]
app = Starlette(
    routes=[
        Route("/", home),
        Route("/health", health),
        Route("/plex/signin", plex_signin, methods=P),
        Route("/plex/waiting", plex_waiting),
        Route("/plex/status", plex_status),
        Route("/plex/cancel", plex_cancel, methods=P),
        Route("/plex/server", plex_server, methods=P),
        Route("/plex/change-server", plex_change_server, methods=P),
        Route("/plex/signout", plex_signout, methods=P),
        Route("/sync", sync_now, methods=P),
        Route("/sync/status", sync_status),
        Route("/library/{key}", library_page),
        Route("/poster/{rating_key:int}", poster),
        Route("/settings", settings_page),
        Route("/settings/keys/{provider}", key_save, methods=P),
        Route("/settings/keys/{provider}/test", key_test, methods=P),
        Route("/settings/keys/{provider}/remove", key_remove, methods=P),
    ],
    middleware=[Middleware(BaseHTTPMiddleware, dispatch=origin_check)],
    lifespan=lifespan,
)
