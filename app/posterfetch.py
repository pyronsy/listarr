"""Download a list's poster from a web link the person gave."""
import re
from urllib.parse import urlsplit

import requests

from . import store

URL_OK = re.compile(r"^https?://[^\s/?#@]+(?:[/?#]\S*)?$", re.I)


def clean_url(raw) -> str:
    """The link if it's a plain http(s) address, else ''. No spaces, no embedded sign-in, at most 500 characters."""
    url = str(raw or "").strip()
    if len(url) > 500 or not URL_OK.match(url):
        return ""
    try:
        parts = urlsplit(url)
        if not parts.hostname or parts.username or parts.password:
            return ""
        parts.port  # raises for a bad port
    except ValueError:
        return ""
    return url


def fetch(url: str):
    """Returns (image bytes, '') or (None, a short reason that is safe to show)."""
    try:
        with requests.Session() as s:
            s.max_redirects = 3
            r = s.get(url, stream=True, timeout=(5, 20), headers={"User-Agent": "Listarr", "Accept": "image/*"})
            with r:
                if r.status_code != 200:
                    return None, f"the site answered {r.status_code}"
                data = b""
                for chunk in r.iter_content(65536):
                    data += chunk
                    if len(data) > store.MAX_POSTER:
                        return None, "the image is over 5 MB"
    except requests.RequestException:
        return None, "the link couldn't be reached"
    if not store.image_type(data):
        return None, "the link isn't a JPEG, PNG or WebP image"
    return data, ""


def refresh() -> list:
    """Download every list's poster link and keep the image. Returns warnings; a failed download keeps the old poster."""
    problems = []
    for list_id, (name, url) in store.poster_urls().items():
        data, why = fetch(url)
        if data is None:
            problems.append(f"Poster link for '{name}' wasn't used: {why}")
        else:
            store.set_poster(list_id, data)
    return problems
