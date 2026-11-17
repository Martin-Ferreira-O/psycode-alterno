"""Secretos entregados por el VPS, ligados a la instalación y al origen Smile."""
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

import httpx

from .filesystem import durable_unlink, file_mutation_lock, private_directory
from .settings_file import protected_config, read_private_text, write_private_text

ENDPOINT = "/api/v1/internal/smile-credentials"


def _location(env_file=None):
    config = Path(env_file or os.getenv("PSYCODE_ENV_FILE", ".env")).absolute()
    protected = os.name == "nt" or protected_config(config)
    return config.with_name("." + config.name + ".smile" + (".dpapi" if protected else ".json")), protected


def _scope(config):
    material = [config.backend_url.rstrip("/"), config.box_id, config.agent_token]
    return hashlib.sha256(json.dumps(material).encode()).hexdigest()


def _validate(data, profile=None):
    if (not isinstance(data, dict) or set(data) != {"version", "revision", "source", "url", "username", "password"}
            or data["version"] != "1" or type(data["revision"]) is not int or data["revision"] < 0
            or not isinstance(data["source"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["source"])
            or not isinstance(data["url"], str) or len(data["url"]) > 2048 or re.search(r"[\s\\?#]", data["url"])):
        raise ValueError("SMILE_CREDENTIALS_INVALID")
    url = urlsplit(data["url"])
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.port == 0 or not url.path.endswith("/index.php/")):
        raise ValueError("SMILE_CREDENTIALS_INVALID")
    if any(not isinstance(data[key], str) or not data[key].strip() or len(data[key]) > 1024
           or any(char in data[key] for char in "\x00\r\n") for key in ("username", "password")):
        raise ValueError("SMILE_CREDENTIALS_INVALID")
    if profile is not None and any(data[key] != getattr(profile, key) for key in ("source", "url", "revision")):
        raise ValueError("SMILE_CREDENTIALS_PROFILE_CHANGED")
    return data


def clear_credentials(*, env_file=None):
    path, _ = _location(env_file)
    with file_mutation_lock(path):
        durable_unlink(path)
        durable_unlink(path.with_name(path.name + ".part"))


def sync_credentials(config, profile=None, *, env_file=None):
    """Sin respaldo silencioso ante fallos: se reintenta sin consultar Smile."""
    url = urlsplit(config.backend_url)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("SMILE_SERVER_HTTPS_REQUIRED")
    response = httpx.get(config.backend_url.rstrip("/") + ENDPOINT,
                         headers={"Authorization": "Agent " + config.agent_token},
                         timeout=min(5, config.http_timeout), follow_redirects=False)
    if response.status_code != 200:
        raise ValueError("SMILE_CREDENTIALS_UNAVAILABLE")
    try:
        body = response.json()
        if body.get("success") is not True or "data" not in body:
            raise ValueError()
        data = body["data"]
    except (ValueError, TypeError, AttributeError):
        raise ValueError("SMILE_CREDENTIALS_INVALID") from None
    if data is None:
        clear_credentials(env_file=env_file)
        if profile is not None:
            raise ValueError("SMILE_CREDENTIALS_PROFILE_CHANGED")
        return
    _validate(data, profile)
    path, protected = _location(env_file)
    private_directory(path.parent)
    saved = json.dumps({"scope": _scope(config), "credentials": data})
    with file_mutation_lock(path):
        if read_private_text(path, protected=protected) != saved:
            write_private_text(path, saved, protected=protected)


def load_credentials(config, profile):
    path, protected = _location()
    try:
        saved = json.loads(read_private_text(path, protected=protected))
        if saved["scope"] != _scope(config):
            raise ValueError()
        data = _validate(saved["credentials"], profile)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("SMILE_CREDENTIALS_MISSING_OR_INVALID") from None
    return data["username"], data["password"]
