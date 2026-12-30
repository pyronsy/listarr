import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlparse

import requests
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from . import config, keys, plexsrv, plextv, posterfetch, search, seerr, store, sync

BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))
SYNC_MINUTES = int(os.getenv("SYNC_INTERVAL_MINUTES", "0") or 0)
PAGE_SIZE = 60
VERSION = "2.15.0"
TYPE_NAMES = {"movie": "Movies", "show": "TV shows", "artist": "Music", "photo": "Photos"}


def go(url: str):
    return RedirectResponse(url, status_code=303)


def render(request, name: str, **ctx):
    can_browse = any(l["type"] in sync.BROWSABLE for l in store.libraries())
    return templates.TemplateResponse(request, name, {"version": VERSION, "can_browse": can_browse,
                                                      "missing_total": store.missing_count(), **ctx})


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

BACK_OK = re.compile(r"^/(library/[^/?#\\]+|search)(\?[^#\\]*)?$")
NOTE_KEYS = ("n", "c", "d", "to", "w")


def clean_name(value) -> str:
    return " ".join(str(value or "").split())[:100]


def _with(url: str, **params) -> str:
    """url with its note parameters replaced by the given ones."""
    path, _, query = url.partition("?")
    kept = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k not in NOTE_KEYS]
    kept += [(k, str(v)) for k, v in params.items()]
    return path + ("?" + urlencode(kept) if kept else "")


def _int(value, default=0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def list_note(q) -> tuple:
    """(text, is_error) for the result of an add-to-list action, built from fixed codes only."""
    code, c, d = q.get("n", ""), _int(q.get("c")), _int(q.get("d"))
    target = store.get_list(_int(q.get("to"), -1))
    name = f'"{target["path"]}"' if target else "the list"
    if code == "done":
        text = f"Added {c} title{'' if c == 1 else 's'} to {name}."
        w = _int(q.get("w"))
        if w:
            text += f" {w} {'is' if w == 1 else 'are'} not in your library yet and will join automatically when they arrive."
        if d:
            text += f" {d} {'was' if d == 1 else 'were'} already there."
        return text, False
    if code == "created":
        return f"Created {name} and added {c} title{'' if c == 1 else 's'}.", False
    if code == "n":
        return "Tick at least one title first.", True
    if code == "name":
        return "Give the new list a name.", True
    if code == "nolist":
        return "That list no longer exists.", True
    return "", False


def browsable_libraries() -> list:
    return [l for l in store.libraries() if l["type"] in sync.BROWSABLE]


def library_path(keys, everything) -> str:
    """The address part for a set of libraries: 'all', or the keys joined by commas."""
    have = {l["key"] for l in everything}
    keys = [k for k in dict.fromkeys(keys) if k in have]
    return "all" if set(keys) == have else ",".join(keys)


async def library_select(request):
    """The library selector: send the ticked libraries (and the current search/filter) to the library page."""
    qp = request.query_params
    path = library_path(qp.getlist("lib"), browsable_libraries())
    if not path:
        return go("/")
    params = [(k, qp.get(k, "").strip()[:100]) for k in ("q", "list") if qp.get(k, "").strip()]
    params += [("hide", h) for h in qp.getlist("hide") if h.isdigit()]
    params += [("hide_all", "1")] if qp.get("hide_all") == "1" else []
    return go(f"/library/{path}" + ("?" + urlencode(params) if params else ""))


async def library_page(request):
    everything = browsable_libraries()
    raw = request.path_params["key"]
    chosen = [l for l in everything if raw == "all" or l["key"] in raw.split(",")]
    if not chosen:
        return go("/")
    keys = [l["key"] for l in chosen]
    path = library_path(keys, everything)
    if path != raw:                       # tidy addresses: unknown keys dropped, "all" spelled the same way
        return go(f"/library/{path}" + ("?" + request.url.query if request.url.query else ""))
    names = {l["key"]: l["title"] for l in everything}
    lib = {"key": path, "title": "All libraries" if path == "all" else " + ".join(l["title"] for l in chosen)}
    multi = len(keys) > 1
    qp = request.query_params
    q = qp.get("q", "").strip()[:100]
    all_lists = store.lists()
    flt = qp.get("list", "")
    flt_id = flt[4:] if flt.startswith("not-") else flt
    if flt != "none" and not (flt_id.isdigit() and any(str(l["id"]) == flt_id for l in all_lists)):
        flt = flt_id = ""
    known = {l["id"] for l in all_lists}
    hide = sorted({int(h) for h in qp.getlist("hide") if h.isdigit() and int(h) in known})
    hidden_names = [l["path"] for l in all_lists if l["id"] in hide]
    hide_all = bool(all_lists) and qp.get("hide_all") == "1"
    hide_arg = "all" if hide_all else hide
    page = max(1, _int(qp.get("page"), 1))
    total = store.count_titles(keys, q, flt, hide_arg)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(page, pages)
    rows = store.titles(keys, q, (page - 1) * PAGE_SIZE, PAGE_SIZE, flt, hide_arg)
    member = store.memberships_for([(r["library_key"], r["rating_key"]) for r in rows])
    for r in rows:
        r["lists"] = member.get((r["library_key"], r["rating_key"]), [])
        r["library_title"] = names.get(r["library_key"], "")

    def link(n):
        params = [(k, v) for k, v in (("q", q), ("list", flt)) if v] + [("hide", h) for h in hide] + ([("hide_all", "1")] if hide_all else [])
        if n > 1:
            params.append(("page", n))
        return f"/library/{path}" + ("?" + urlencode(params) if params else "")

    note, note_bad = list_note(qp)
    flt_name = next((l["path"] for l in all_lists if str(l["id"]) == flt_id), "")
    return render(request, "library.html", lib=lib, multi=multi, everything=everything, selected=set(keys),
                  all_selected=path == "all", rows=rows, q=q, page=page, pages=pages, total=total,
                  lists=all_lists, flt=flt, flt_name=flt_name, hide=hide, hide_all=hide_all, hidden_names=hidden_names, back=link(page),
                  prev_url=link(page - 1), next_url=link(page + 1), note=note, note_bad=note_bad)


async def lists_add(request):
    """Add the ticked titles to an existing list, or to a new list made on the spot."""
    form = await request.form()
    back = str(form.get("back", ""))
    if not BACK_OK.match(back):
        back = "/"
    ok = {l["key"] for l in browsable_libraries()}
    default = str(form.get("library", ""))
    by_lib: dict = {}
    for i in form.getlist("item"):  # "library|title", or just "title" with a single library field
        lib_key, sep, rating = str(i).partition("|")
        if not sep:
            lib_key, rating = default, str(i)
        if lib_key in ok and rating:
            by_lib.setdefault(lib_key, []).append(rating)
    if not form.getlist("item"):
        return go(_with(back, n="n"))
    if not by_lib:  # the ticked titles belong to no library we can browse
        return go(back)
    target = str(form.get("target", ""))
    created = False
    if target == "new":
        name = clean_name(form.get("new_name"))
        if not name:
            return go(_with(back, n="name"))
        list_id, created = store.create_list(name)
    else:
        list_id = _int(target, -1)
        if not store.get_list(list_id):
            return go(_with(back, n="nolist"))
    added = already = 0
    for lib_key, ratings in by_lib.items():
        a, d = store.add_to_list(list_id, lib_key, ratings)
        added, already = added + a, already + d
    return go(_with(back, n="created" if created and not already else "done", c=added, d=already, to=list_id))


# ---- Search the title databases ----------------------------------------------------------------

async def search_page(request):
    qp = request.query_params
    providers = search.available()
    ids = [p["id"] for p in providers]
    source = qp.get("source") if qp.get("source") in ids else (ids[0] if ids else "")
    kind = qp.get("kind") if qp.get("kind") in ("movie", "show") else "all"
    q = " ".join(qp.get("q", "").split())[:100]
    results, error, matches = [], "", {}
    if q and source:
        try:
            results = await asyncio.to_thread(search.run, source, q, kind)
        except search.SearchError as e:
            error = str(e)
        except Exception:
            error = "The search failed. Try again."
        matches = store.library_matches(results)
        on_lists = store.lists_for(results)
        for n, r in enumerate(results):
            r["json"] = json.dumps(r)
            r["library"] = matches.get(n)
            r["lists"] = on_lists.get(n, [])
    params = {k: v for k, v in (("q", q), ("source", source), ("kind", kind if kind != "all" else "")) if v}
    back = "/search" + ("?" + urlencode(params) if params else "")
    note, note_bad = list_note(qp)
    return render(request, "search.html", providers=providers, source=source, kind=kind, q=q, results=results,
                  error=error, lists=store.lists(), back=back, note=note, note_bad=note_bad)


async def lists_add_external(request):
    """Add ticked search results to a list. Titles not in the library are kept until they arrive."""
    form = await request.form()
    back = str(form.get("back", ""))
    if not BACK_OK.match(back):
        back = "/search"
    items = []
    for raw in form.getlist("item")[:50]:
        try:
            item = search.clean_item(json.loads(str(raw)))
        except ValueError:
            item = None
        if item:
            items.append(item)
    if not items:
        return go(_with(back, n="n"))
    target = str(form.get("target", ""))
    created = False
    if target == "new":
        name = clean_name(form.get("new_name"))
        if not name:
            return go(_with(back, n="name"))
        list_id, created = store.create_list(name)
    else:
        list_id = _int(target, -1)
        if not store.get_list(list_id):
            return go(_with(back, n="nolist"))
    added = already = waiting = 0
    for item in items:
        if not store.library_matches([item]):
            item = await asyncio.to_thread(search.enrich, item)
        where, new = store.add_external(list_id, item)
        if new:
            added += 1
            waiting += where == "wanted"
        else:
            already += 1
    return go(_with(back, n="created" if created and not already else "done", c=added, d=already, w=waiting, to=list_id))


# ---- Lists --------------------------------------------------------------------------------------

LIST_NOTES = {
    "created": ("List created.", False),
    "exists": ("A list with that name already exists.", True),
    "name": ("Give the list a name.", True),
    "renamed": ("List saved.", False),
    "badparent": ("A list can't be moved inside itself or one of its own sub-lists.", True),
    "subcreated": ("Sub-list created.", False),
    "removed": ("Removed from the list.", False),
    "deleted": ("List deleted.", False),
    "noseerr": ("Link Seerr on the API keys page first.", True),
    "nothing": ("Nothing to request: every title here is already in your library or already requested.", False),
    "tick": ("Tick at least one title that isn't in your library yet.", True),
    "pick": ("Tick at least one title first.", True),
    "nolist": ("That isn't a sub-list of this list.", True),
    "posterok": ("Poster saved. It goes to Plex on the next sync.", False),
    "posterbad": ("That wasn't a JPEG, PNG or WebP image under 5 MB.", True),
    "urlok": ("Link saved. The image is downloaded and sent to Plex on the next sync.", False),
    "urlbad": ("That isn't a valid http or https link.", True),
    "urlremoved": ("Poster link removed.", False),
    "posterdel": ("Poster removed. Plex keeps the one it already has until you change it there.", False),
}


def request_note(q) -> tuple:
    """Message for the result of a Seerr request, from counts and fixed codes only."""
    c, d, i, x = (_int(q.get(k)) for k in ("c", "d", "i", "x"))
    parts = []
    if c:
        parts.append(f"Requested {c} title{'' if c == 1 else 's'} in Seerr.")
    if d:
        parts.append(f"{d} {'was' if d == 1 else 'were'} already requested.")
    if i:
        parts.append(f"{i} couldn't be requested because no TMDB ID could be found (add a TMDB key on the API keys page).")
    if x:
        parts.append(f"{x} couldn't be requested: Seerr refused or couldn't be reached.")
    stop = {"quota": " Seerr's request limit was reached, so the rest were not sent.",
            "badkey": " Seerr rejected the saved key, so the rest were not sent.",
            "unreachable": " Seerr couldn't be reached, so the rest were not sent."}.get(q.get("stop", ""), "")
    return (" ".join(parts) or "Nothing was requested.") + stop, bool(i or x or stop)


async def lists_page(request):
    note, bad = LIST_NOTES.get(request.query_params.get("n", ""), ("", False))
    return render(request, "lists.html", lists=store.lists(), note=note, note_bad=bad)


async def lists_create(request):
    form = await request.form()
    name = clean_name(form.get("name"))
    if not name:
        return go("/lists?n=name")
    parent = _int(form.get("parent"), -1)
    parent = parent if store.get_list(parent) else None
    list_id, created = store.create_list(name, clean_name(form.get("description")), parent)
    back = f"/lists/{parent}" if parent and str(form.get("from")) == "detail" else "/lists"
    return go(f"{back}?n=" + (("subcreated" if parent else "created") if created else "exists"))


def _view(hide_sub: bool, sort: str, desc: bool) -> str:
    """The parts of a list page's address that keep its view (hide setting and sort order) when moving between pages."""
    return ("&hide_sub=1" if hide_sub else "") + (f"&sort={sort}" if sort != "title" else "") + ("&dir=desc" if desc else "")


def _view_from(form) -> str:
    sort = form.get("sort") if form.get("sort") in ("title", "year") else "title"
    return _view(form.get("hide_sub") == "1", sort, form.get("dir") == "desc")


async def list_detail(request):
    list_id = request.path_params["list_id"]
    lst = store.get_list(list_id)
    if not lst:
        return go("/lists")
    qp = request.query_params
    subs = store.descendants(list_id)
    hide_sub = bool(subs) and qp.get("hide_sub") == "1"
    exclude = subs if hide_sub else ()
    sort = qp.get("sort") if qp.get("sort") in ("title", "year") else "title"
    desc = qp.get("dir") == "desc"
    wanted = store.list_wanted(list_id, exclude)
    total = store.count_list(list_id, exclude) + len(wanted)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, _int(qp.get("page"), 1)), pages)
    rows = store.list_entries(list_id, (page - 1) * PAGE_SIZE, PAGE_SIZE, sort, desc, exclude)
    note, bad = LIST_NOTES.get(qp.get("n", ""), ("", False))
    if qp.get("n") == "requested":
        note, bad = request_note(qp)
    elif qp.get("n") in ("done", "created"):
        note, bad = list_note(qp)
    to_request = sum(1 for w in store.list_wanted(list_id) if not w["requested_at"])
    everything = store.lists()
    banned = store.descendants(list_id) | {list_id}
    crumbs, cur, seen = [], lst, set()
    while cur and cur["parent_id"] and cur["parent_id"] not in seen:
        seen.add(cur["parent_id"])
        cur = next((l for l in everything if l["id"] == cur["parent_id"]), None)
        if cur:
            crumbs.insert(0, cur)
    return render(request, "list_detail.html", lst=lst, rows=rows, total=total, page=page, pages=pages,
                  wanted=wanted, crumbs=crumbs, children=[l for l in everything if l["parent_id"] == list_id],
                  parent_choices=[l for l in everything if l["id"] not in banned],
                  sub_choices=[l for l in everything if l["id"] in store.descendants(list_id)], note=note, note_bad=bad, seerr_linked=seerr.linked(),
                  to_request=to_request, has_subs=bool(subs), hide_sub=hide_sub, sort=sort, desc=desc,
                  view=_view(hide_sub, sort, desc),
                  has_poster=store.has_poster(list_id), poster_url=store.get_poster_url(list_id))


async def list_poster_upload(request):
    list_id = request.path_params["list_id"]
    if not store.get_list(list_id):
        return go("/lists")
    form = await request.form()
    up = form.get("poster")
    data = b""
    if up is not None and hasattr(up, "read"):
        data = await up.read(store.MAX_POSTER + 1)
    ok = bool(data) and store.set_poster(list_id, data)
    if ok:
        store.set_poster_url(list_id, "")  # an uploaded image replaces any link, or the next sync would swap it back
    return go(f"/lists/{list_id}?n=" + ("posterok" if ok else "posterbad"))


async def list_poster_link(request):
    list_id = request.path_params["list_id"]
    if not store.get_list(list_id):
        return go("/lists")
    form = await request.form()
    raw = str(form.get("poster_url", "")).strip()
    url = posterfetch.clean_url(raw)
    if raw and not url:
        return go(f"/lists/{list_id}?n=urlbad")
    store.set_poster_url(list_id, url)
    return go(f"/lists/{list_id}?n=" + ("urlok" if url else "urlremoved"))


async def list_poster_remove(request):
    list_id = request.path_params["list_id"]
    store.remove_poster(list_id)
    store.set_poster_url(list_id, "")
    return go(f"/lists/{list_id}?n=posterdel")


async def list_poster_image(request):
    p = store.get_poster(request.path_params["list_id"])
    if not p:
        return Response(status_code=404)
    return Response(p[1], media_type=p[0], headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
                                                    "Content-Security-Policy": "default-src 'none'; sandbox"})


async def list_rename(request):
    list_id = request.path_params["list_id"]
    if not store.get_list(list_id):
        return go("/lists")
    form = await request.form()
    name = clean_name(form.get("name"))
    if not name:
        return go(f"/lists/{list_id}?n=name")
    ok = store.rename_list(list_id, name, clean_name(form.get("description")))
    if ok and "parent" in form:
        wanted_parent = _int(form.get("parent"), 0) or None
        if not store.set_parent(list_id, wanted_parent):
            return go(f"/lists/{list_id}?n=badparent")
    return go(f"/lists/{list_id}?n=" + ("renamed" if ok else "exists"))


async def list_delete(request):
    store.delete_list(request.path_params["list_id"])
    return go("/lists?n=deleted")


def _request_wanted(wanted: list) -> dict:
    """Send the titles to Seerr one by one (runs in a worker thread)."""
    cfg = config.load()
    url, key, tmdb_key = cfg["seerr_url"], cfg["seerr_key"], cfg.get("tmdb_key", "")
    out = {"c": 0, "d": 0, "i": 0, "x": 0, "stop": ""}
    for w in wanted[:100]:
        tmdb = w["tmdb_id"]
        if not tmdb and tmdb_key:
            tmdb = search.find_tmdb(tmdb_key, w["kind"], w["imdb_id"], w["tvdb_id"])
            if tmdb:
                store.set_wanted_tmdb(w["id"], tmdb)
        if not tmdb:
            out["i"] += 1
            continue
        result = seerr.request_title(url, key, w["kind"], tmdb)
        if result in ("requested", "already"):
            store.mark_requested(w["id"])
            out["c" if result == "requested" else "d"] += 1
        elif result in ("quota", "badkey", "unreachable"):
            out["x"] += 1 if result == "unreachable" else 0
            out["stop"] = result
            break
        else:
            out["x"] += 1
    return out


async def list_to_sublist(request):
    """Add the ticked titles of this list to one of its sub-lists (or a new sub-list made on the spot)."""
    list_id = request.path_params["list_id"]
    if not store.get_list(list_id):
        return go("/lists")
    form = await request.form()
    page = _int(form.get("page"), 1)
    here = f"/lists/{list_id}?page={page}" + _view_from(form)
    library, wanted = {}, []
    for pair in form.getlist("item"):
        pair = str(pair)
        if pair.startswith("w:"):
            wanted.append(_int(pair[2:], -1))
        else:
            lib_key, _, rating = pair.partition("|")
            if rating:
                library.setdefault(lib_key, []).append(rating)
    if not library and not wanted:
        return go(here + "&n=pick")
    target, created = str(form.get("target", "")), False
    if target == "new":
        name = clean_name(form.get("new_name"))
        if not name:
            return go(here + "&n=name")
        target_id, created = store.create_list(name, "", list_id)
        if not created and target_id not in store.descendants(list_id):
            return go(here + "&n=exists")            # that name belongs to a list somewhere else
    else:
        target_id = _int(target, -1)
        if target_id not in store.descendants(list_id):
            return go(here + "&n=nolist")
    added = already = 0
    for lib_key, ratings in library.items():
        a, d = store.add_to_list(target_id, lib_key, ratings)
        added, already = added + a, already + d
    a, d = store.add_wanted_to_list(target_id, wanted)
    added, already = added + a, already + d
    return go(here + "&" + urlencode({"n": "created" if created and not already else "done", "c": added, "d": already, "to": target_id}))


async def list_request(request):
    """Request, in Seerr, the titles on this list that aren't in the library yet."""
    list_id = request.path_params["list_id"]
    if not store.get_list(list_id):
        return go("/lists")
    if not seerr.linked():
        return go(f"/lists/{list_id}?n=noseerr")
    form = await request.form()
    wanted = store.list_wanted(list_id)
    if form.get("scope") == "ticked":
        ticked = {_int(str(p)[2:], -1) for p in form.getlist("item") if str(p).startswith("w:")}
        wanted = [w for w in wanted if w["id"] in ticked]
        if not wanted:
            return go(f"/lists/{list_id}?n=tick")
    else:
        wanted = [w for w in wanted if not w["requested_at"]]
        if not wanted:
            return go(f"/lists/{list_id}?n=nothing")
    out = await asyncio.to_thread(_request_wanted, wanted)
    return go(f"/lists/{list_id}?" + urlencode({"n": "requested", **{k: v for k, v in out.items() if v}}))


MISSING_NOTES = {
    "noseerr": ("Link Seerr on the API keys page first.", True),
    "nothing": ("Nothing to request: every missing title is already requested.", False),
    "tick": ("Tick at least one title first.", True),
    "removed": ("Removed from all lists.", False),
}


async def missing_page(request):
    qp = request.query_params
    total = store.missing_count()
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, _int(qp.get("page"), 1)), pages)
    rows = store.missing_entries((page - 1) * PAGE_SIZE, PAGE_SIZE)
    note, bad = MISSING_NOTES.get(qp.get("n", ""), ("", False))
    if qp.get("n") == "requested":
        note, bad = request_note(qp)
    return render(request, "missing.html", rows=rows, total=total, page=page, pages=pages, note=note, note_bad=bad,
                  seerr_linked=seerr.linked(), to_request=len(store.missing_unrequested()))


async def missing_request(request):
    """Request missing titles in Seerr: one (the row's button), the ticked ones, or all that aren't requested yet."""
    form = await request.form()
    page = _int(form.get("page"), 1)
    here = f"/missing?page={page}"
    if not seerr.linked():
        return go(here + "&n=noseerr")
    if form.get("one"):
        wanted = store.missing_by_id([_int(form.get("one"), -1)])
        if not wanted:
            return go(here + "&n=tick")
    elif form.get("scope") == "ticked":
        wanted = store.missing_by_id([_int(str(p)[2:], -1) for p in form.getlist("item") if str(p).startswith("w:")])
        if not wanted:
            return go(here + "&n=tick")
    else:
        wanted = store.missing_unrequested()
        if not wanted:
            return go(here + "&n=nothing")
    out = await asyncio.to_thread(_request_wanted, wanted)
    return go(here + "&" + urlencode({"n": "requested", **{k: v for k, v in out.items() if v}}))


async def missing_remove(request):
    form = await request.form()
    ids = [_int(str(p)[2:], -1) for p in form.getlist("item") if str(p).startswith("w:")]
    page = _int(form.get("page"), 1)
    if not store.delete_wanted([i for i in ids if i > 0]):
        return go(f"/missing?page={page}&n=tick")
    return go(f"/missing?page={page}&n=removed")


async def list_remove(request):
    list_id = request.path_params["list_id"]
    form = await request.form()
    store.remove_wanted(list_id, [_int(str(p)[2:]) for p in form.getlist("item") if str(p).startswith("w:")])
    for pair in form.getlist("item"):  # "library_key|rating_key"
        lib_key, _, rating_key = str(pair).partition("|")
        if rating_key:
            store.remove_from_list(list_id, lib_key, [rating_key])
    page = _int(form.get("page"), 1)
    return go(f"/lists/{list_id}?n=removed&page={page}" + _view_from(form))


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


SEERR_NOTES = {
    "saved": ("Seerr is linked.", False),
    "saved_unreachable": ("Saved, but Seerr couldn't be reached at that address, so the link isn't confirmed.", True),
    "rejected": ("Seerr rejected that API key, so nothing was saved.", True),
    "badurl": ("That doesn't look like a web address. Try something like http://192.168.1.10:5055", True),
    "needkey": ("Paste the Seerr API key too.", True),
    "tested": ("Seerr accepted the saved key.", False),
    "tested_rejected": ("Seerr rejected the saved key.", True),
    "tested_unreachable": ("Couldn't reach Seerr at the saved address.", True),
    "removed": ("Seerr unlinked.", False),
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
    s_text, s_bad = SEERR_NOTES.get(q.get("s", ""), ("", False))
    return render(request, "settings.html", providers=providers, note=note, note_bad=note_bad,
                  seerr_url=cfg.get("seerr_url", ""), seerr_saved=seerr.linked(), seerr_note=s_text, seerr_bad=s_bad,
                  push_collections=cfg.get("push_collections", True), coll_saved=q.get("c") == "saved")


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


async def seerr_save(request):
    form = await request.form()
    url = seerr.normalize(form.get("url"))
    cfg = config.load()
    key = str(form.get("key", "")).strip() or cfg.get("seerr_key", "")
    if not url:
        return go("/settings?s=badurl#seerr")
    if not key:
        return go("/settings?s=needkey#seerr")
    result = await asyncio.to_thread(seerr.test, url, key)
    if result == "rejected":
        return go("/settings?s=rejected#seerr")
    config.update(seerr_url=url, seerr_key=key)
    return go("/settings?s=" + ("saved" if result == "ok" else "saved_unreachable") + "#seerr")


async def seerr_test(request):
    cfg = config.load()
    if not seerr.linked():
        return go("/settings#seerr")
    result = await asyncio.to_thread(seerr.test, cfg["seerr_url"], cfg["seerr_key"])
    return go("/settings?s=" + ("tested" if result == "ok" else f"tested_{result}") + "#seerr")


async def seerr_remove(request):
    config.remove("seerr_url", "seerr_key")
    return go("/settings?s=removed#seerr")


async def collections_setting(request):
    form = await request.form()
    config.update(push_collections=form.get("push") == "1")
    return go("/settings?c=saved#collections")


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
        Route("/library-select", library_select),
        Route("/library/{key}", library_page),
        Route("/search", search_page),
        Route("/missing", missing_page),
        Route("/missing/request", missing_request, methods=P),
        Route("/missing/remove", missing_remove, methods=P),
        Route("/lists/add", lists_add, methods=P),
        Route("/lists/add-external", lists_add_external, methods=P),
        Route("/lists", lists_page),
        Route("/lists/create", lists_create, methods=P),
        Route("/lists/{list_id:int}", list_detail),
        Route("/lists/{list_id:int}/rename", list_rename, methods=P),
        Route("/lists/{list_id:int}/poster", list_poster_upload, methods=P),
        Route("/lists/{list_id:int}/poster-link", list_poster_link, methods=P),
        Route("/lists/{list_id:int}/poster/remove", list_poster_remove, methods=P),
        Route("/lists/{list_id:int}/poster.img", list_poster_image),
        Route("/lists/{list_id:int}/delete", list_delete, methods=P),
        Route("/lists/{list_id:int}/remove", list_remove, methods=P),
        Route("/lists/{list_id:int}/request", list_request, methods=P),
        Route("/lists/{list_id:int}/to-sublist", list_to_sublist, methods=P),
        Route("/poster/{rating_key:int}", poster),
        Route("/settings", settings_page),
        Route("/settings/seerr", seerr_save, methods=P),
        Route("/settings/seerr/test", seerr_test, methods=P),
        Route("/settings/seerr/remove", seerr_remove, methods=P),
        Route("/settings/collections", collections_setting, methods=P),
        Route("/settings/keys/{provider}", key_save, methods=P),
        Route("/settings/keys/{provider}/test", key_test, methods=P),
        Route("/settings/keys/{provider}/remove", key_remove, methods=P),
    ],
    middleware=[Middleware(BaseHTTPMiddleware, dispatch=origin_check)],
    lifespan=lifespan,
)
