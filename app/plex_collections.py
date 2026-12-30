"""Push lists into Plex as collections, then read them back to check they match."""
from . import plexsrv, posterfetch, store


def _key(title: str) -> str:
    return title.strip().casefold()


def push(url: str, token: str, cid: str, libs: list, scrub=str) -> dict:
    """Make each list a collection in every library it has titles in. Returns counts, the number of
    collections checked, and any problems (a collection that doesn't match what Plex now reports counts as one)."""
    res = {"collections": 0, "created": 0, "added": 0, "removed": 0, "deleted": 0, "verified": 0, "posters": 0, "problems": []}
    machine = ""
    res["problems"] += posterfetch.refresh()
    for lib in libs:
        key, kind, name = lib["key"], lib["type"], lib["title"]
        mine, wanted = store.collection_rows(key), store.collection_targets(key)
        if kind not in plexsrv.PLEX_TYPE or not (mine or wanted):
            continue  # nothing to write or clean up here, so Plex isn't asked anything
        if not machine:
            machine = plexsrv.machine_id(url, token, cid)
            if not machine:
                raise RuntimeError("Plex didn't report its server id")
        try:
            existing = plexsrv.collections(url, token, cid, key)
        except Exception as e:
            res["problems"].append(f"{name}: couldn't read collections ({scrub(e)})")
            continue
        by_id = {c["id"]: c["title"] for c in existing}
        by_name = {_key(c["title"]): c["id"] for c in existing}
        # lists that were deleted or are now empty here: take their collection out of Plex
        for list_id, (ckey, title, _sig) in mine.items():
            if list_id in wanted:
                continue
            try:
                if ckey in by_id:
                    plexsrv.delete_collection(url, token, cid, ckey)
                    res["deleted"] += 1
                store.forget_collection(list_id, key)
            except Exception as e:
                res["problems"].append(f"{name}: couldn't remove collection '{title}' ({scrub(e)})")
        for list_id, (title, rks) in wanted.items():
            try:
                ckey, _t, sig = mine.get(list_id, ("", "", ""))
                if ckey not in by_id:
                    ckey, sig = by_name.get(_key(title), ""), ""  # a collection that already has this name is used
                if not ckey:
                    ckey = plexsrv.create_collection(url, token, cid, machine, key, kind, title, sorted(rks))
                    res["created"] += 1
                    res["added"] += len(rks)
                else:
                    have = plexsrv.collection_members(url, token, cid, ckey)
                    missing = sorted(rks - have)
                    if missing:
                        plexsrv.add_items(url, token, cid, machine, ckey, missing)
                        res["added"] += len(missing)
                    for rk in sorted(have - rks):
                        plexsrv.remove_item(url, token, cid, ckey, rk)
                        res["removed"] += 1
                    if by_id.get(ckey) != title:
                        plexsrv.rename_collection(url, token, cid, key, ckey, title)
                poster = store.get_poster(list_id)
                if poster and poster[2] != sig:  # a new or changed poster goes to Plex once
                    try:
                        plexsrv.upload_poster(url, token, cid, ckey, poster[1], poster[0])
                        sig = poster[2]
                        res["posters"] += 1
                    except Exception as e:
                        res["problems"].append(f"{name}: poster for '{title}' wasn't set ({scrub(e)})")
                store.save_collection(list_id, key, ckey, title, sig)
                res["collections"] += 1
                now = plexsrv.collection_members(url, token, cid, ckey)  # read it back
                if now == rks:
                    res["verified"] += 1
                else:
                    res["problems"].append(
                        f"{name}: collection '{title}' has {len(now)} titles in Plex but the list has {len(rks)}")
            except Exception as e:
                res["problems"].append(f"{name}: collection '{title}' wasn't updated ({scrub(e)})")
    return res


def summary(res: dict) -> str:
    n = res["collections"]
    if not n and not res["deleted"]:
        return "Plex collections: no lists have titles in your libraries yet."
    bits = [f"{res['created']} created" if res["created"] else "", f"{res['added']} titles added" if res["added"] else "",
            f"{res['removed']} titles removed" if res["removed"] else "", f"{res['deleted']} deleted" if res["deleted"] else "",
            f"{res['posters']} poster{'' if res['posters'] == 1 else 's'} set" if res["posters"] else ""]
    extra = f" ({', '.join(b for b in bits if b)})" if any(bits) else " (already up to date)"
    return f"Plex collections: {res['verified']} of {n} checked against Plex and matching{extra}."
