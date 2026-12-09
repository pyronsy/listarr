"""Settings kept as JSON in the data folder. The file holds the Plex token and API keys, so it is mode 600."""
import json
import os
import threading
import uuid

DATA_DIR = os.getenv("DATA_DIR", "/data")
os.makedirs(DATA_DIR, exist_ok=True)
PATH = os.path.join(DATA_DIR, "settings.json")
_lock = threading.Lock()


def load() -> dict:
    try:
        with open(PATH) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _write(data: dict):
    tmp = PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, PATH)


def update(**values) -> dict:
    with _lock:
        data = load()
        data.update(values)
        _write(data)
        return data


def remove(*keys) -> dict:
    with _lock:
        data = load()
        for k in keys:
            data.pop(k, None)
        _write(data)
        return data


def client_id() -> str:
    """A stable id, so Listarr shows up as one device in your Plex account."""
    with _lock:
        data = load()
        cid = data.get("client_id")
        if not cid:
            cid = str(uuid.uuid4())
            data["client_id"] = cid
            _write(data)
        return cid
