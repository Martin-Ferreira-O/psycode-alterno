"""Perfil Smile recibido por el canal HTTPS autenticado del agente."""
from dataclasses import dataclass
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from .smile_credentials import clear_credentials, sync_credentials

CAPABILITY = "agenda.smile-config.v1"
POLL_SECONDS = 5


@dataclass(frozen=True)
class SmileProfile:
    revision: int
    source: str
    url: str
    interval: int
    timeout: int
    request_timeout: int
    format: str
    timezone: str

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict) or set(data) != set(cls.__dataclass_fields__):
            raise ValueError("INVALID_SMILE_PROFILE")
        profile = cls(**data)
        if (type(profile.revision) is not int or profile.revision < 0
                or not isinstance(profile.source, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", profile.source)
                or not isinstance(profile.format, str) or profile.format not in {"smile.json.v1", "smile.excel.v1"}
                or not isinstance(profile.url, str) or len(profile.url) > 2048
                or re.search(r"[\s\\?#]", profile.url)
                or not isinstance(profile.timezone, str) or not 1 <= len(profile.timezone) <= 64):
            raise ValueError("INVALID_SMILE_PROFILE")
        url = urlsplit(profile.url)
        if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
                or url.port == 0 or not url.path.endswith("/index.php/")):
            raise ValueError("INVALID_SMILE_PROFILE")
        for value, maximum in ((profile.interval, 86400), (profile.timeout, 3600), (profile.request_timeout, 300)):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError("INVALID_SMILE_PROFILE")
        if profile.request_timeout > profile.timeout:
            raise ValueError("INVALID_SMILE_PROFILE")
        ZoneInfo(profile.timezone)
        return profile


def fetch_profile(config):
    response = httpx.get(config.backend_url + "/api/v1/internal/smile-configuration",
                         headers={"Authorization": "Agent " + config.agent_token},
                         timeout=min(5, config.http_timeout))
    response.raise_for_status()
    data = response.json()["data"]
    if data is None:
        clear_credentials()
        return None
    profile = SmileProfile.parse(data)
    sync_credentials(config, profile)
    return profile
