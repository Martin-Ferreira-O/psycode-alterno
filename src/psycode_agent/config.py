
import os
import json
import hashlib
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from dotenv import load_dotenv
from .boxes import is_box
from .microphone_preferences import microphone_preference
from .settings_file import protected_config, read_settings
from .settings_file import read_private_text
from .filesystem import atomic_write_json, private_directory, open_private, lock_file
from .protocol import configuration


@dataclass(frozen=True)
class AgentConfig:
    box_id: str
    chunk_duration: int
    chunk_overlap: int
    audio_input: str = ""

    # Configuración de SCRUM-73
    backend_url: str = ""
    agent_token: str = ""
    http_timeout: float = 15.0
    max_retries: int = 3
    retry_backoff: float = 2.0
    control_tick_interval: float = 0.25
    heartbeat_interval: float = 30.0
    control_max_failures: int = 6
    agent_state_root: str = ""
    websocket_url: str = ""
    reconnect_max: float = 30.0
    max_clock_skew: float = 30.0
    min_free_bytes: int = 100 * 1024 * 1024
    audio_v2: bool = False
    autonomous: bool = True
    smile_source: str = ""
    smile_format: str = "smile.json.v1"
    smile_command: str = ""
    smile_interval: float = 300.0
    smile_timeout: float = 300.0
    autonomy_hours: float = 24.0
    wav_budget_bytes: int = 5 * 1024**3
    reserve_bytes: int = 256 * 1024**2
    warning_hours: float = 4.0
    critical_hours: float = 1.0
    checkpoint_interval: float = 1.0
    audio_input_id: str = ""
    control_proxy: str = "direct"
    control_ca_file: str = ""

    @classmethod
    def from_env(cls):
        path = os.getenv("PSYCODE_ENV_FILE", ".env")
        if protected_config(path):
            values = read_settings(path)
            config = cls.from_values(values)
            name, endpoint_id = microphone_preference(path, values)
            return replace(config, audio_input=name, audio_input_id=endpoint_id)
        load_dotenv(path, interpolate=False)
        return cls.from_values(os.environ)

    @classmethod
    def from_values(cls, values):
        get = {key: value for key, value in values.items() if value is not None}.get
        box_id = get("BOX_ID", "").strip()

        if not is_box(box_id):
            raise ValueError(
                "BOX_ID debe tener formato box-N con N positivo"
            )

        duration = int(get("CHUNK_DURATION", "60"))
        overlap = int(get("CHUNK_OVERLAP", "1"))

        if duration < 10:
            raise ValueError(
                "CHUNK_DURATION debe ser al menos 10 segundos"
            )

        if not 0 <= overlap < duration:
            raise ValueError(
                "CHUNK_OVERLAP debe ser menor que la duración"
            )

        # Configuración HTTP
        backend_url = get(
            "PSYCODE_INTERNAL_BASE_URL", ""
        ).strip().rstrip("/")

        agent_token = get(
            "PSYCODE_AGENT_TOKEN", ""
        ).strip()

        http_timeout = float(
            get("HTTP_TIMEOUT", "15")
        )

        max_retries = int(
            get("MAX_RETRIES", "3")
        )

        retry_backoff = float(
            get("RETRY_BACKOFF", "2")
        )

        if http_timeout <= 0:
            raise ValueError(
                "HTTP_TIMEOUT debe ser mayor que cero"
            )

        if max_retries < 1:
            raise ValueError(
                "MAX_RETRIES debe ser al menos 1"
            )

        if retry_backoff < 0:
            raise ValueError(
                "RETRY_BACKOFF no puede ser negativo"
            )

        control_tick_interval = float(
            get("CONTROL_TICK_INTERVAL", "0.25")
        )

        heartbeat_interval = float(
            get("HEARTBEAT_INTERVAL", "30")
        )

        if control_tick_interval <= 0:
            raise ValueError("CONTROL_TICK_INTERVAL debe ser positivo")

        if heartbeat_interval <= 0:
            raise ValueError("HEARTBEAT_INTERVAL debe ser positivo")

        control_max_failures = int(
            get("CONTROL_MAX_FAILURES", "6")
        )

        if control_max_failures < 1:
            raise ValueError(
                "CONTROL_MAX_FAILURES debe ser al menos 1"
            )

        agent_state_root = Path(
            get(
                "AGENT_STATE_ROOT",
                str(Path.home() / ".psycode" / "capture-agent-state"),
            )
        ).expanduser()

        if not agent_state_root.is_absolute():
            raise ValueError("AGENT_STATE_ROOT debe ser una ruta absoluta")

        autonomy = float(get("AUTONOMY_HOURS", "24"))
        budget = int(get("WAV_BUDGET_BYTES", str(5 * 1024**3)))
        reserve = int(get("CLOSE_RESERVE_BYTES", str(256 * 1024**2)))
        warning = float(get("STORAGE_WARNING_HOURS", "4"))
        critical = float(get("STORAGE_CRITICAL_HOURS", "1"))
        checkpoint = float(get("CHECKPOINT_INTERVAL", "1"))
        import math
        if (not all(math.isfinite(v) for v in (autonomy, warning, critical, checkpoint))
                or min(autonomy, budget, reserve, warning, critical, checkpoint) <= 0
                or critical > warning or checkpoint > 1
                or budget < 32000 * duration / (duration - overlap) * autonomy * 3600):
            raise ValueError("INVALID_STORAGE_POLICY")

        control_proxy = get("CONTROL_PROXY", "direct").strip()
        control_ca_file = get("CONTROL_CA_FILE", "").strip()
        if control_proxy not in {"direct", "system"}:
            raise ValueError("INVALID_CONTROL_PROXY")
        return cls(
            control_proxy=control_proxy, control_ca_file=control_ca_file,
            autonomy_hours=autonomy, wav_budget_bytes=budget, reserve_bytes=reserve,
            warning_hours=warning, critical_hours=critical, checkpoint_interval=checkpoint,
            websocket_url=get("PSYCODE_WEBSOCKET_URL", backend_url.replace("https://", "wss://").replace("http://", "ws://") + "/ws/v1/agents"),
            reconnect_max=float(get("RECONNECT_MAX", "30")),
            max_clock_skew=float(get("MAX_CLOCK_SKEW", "30")),
            min_free_bytes=int(get("MIN_FREE_BYTES", str(100 * 1024 * 1024))),
            smile_source=get("SMILE_SOURCE", ""),
            smile_format=get("SMILE_FORMAT", "smile.json.v1"),
            smile_command=get("SMILE_COMMAND", ""),
            smile_interval=float(get("SMILE_INTERVAL", "300")),
            smile_timeout=float(get("SMILE_TIMEOUT", "300")),
            box_id=box_id,
            audio_input=get("AUDIO_INPUT", "").strip(),
            chunk_duration=duration,
            chunk_overlap=overlap,
            backend_url=backend_url,
            agent_token=agent_token,
            http_timeout=http_timeout,
            max_retries=max_retries,
            retry_backoff=retry_backoff,
            control_tick_interval=control_tick_interval,
            heartbeat_interval=heartbeat_interval,
            control_max_failures=control_max_failures,
            agent_state_root=str(agent_state_root),
        )


def state_root(config):
    return Path(getattr(config, "agent_state_root", "") or Path.home() / ".psycode" / "capture-agent-state")


def configuration_values(config):
    return {"heartbeat_interval": int(config.heartbeat_interval) if float(config.heartbeat_interval).is_integer() else config.heartbeat_interval}


def configuration_path(config):
    scope = hashlib.sha256((config.backend_url + "\0" + config.agent_token.split(".")[0]).encode()).hexdigest()[:24]
    # The box root belongs to CommandJournal, which quarantines non-command
    # JSON files during recovery. Keep configuration records in their own
    # subdirectory without changing command recovery or capture persistence.
    return state_root(config) / config.box_id / "configuration" / (scope + ".json")


@contextmanager
def configuration_journal(config):
    # Stable PC/endpoint scope; credential rotation must never restore an old
    # secret. This journal intentionally contains no credentials or URLs.
    path = configuration_path(config)
    root = path.parent
    private_directory(root)
    with os.fdopen(open_private(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR), "r+b") as stream:
        lock_file(stream)
        raw = read_private_text(path)
        state = json.loads(raw) if raw else {"remote_version": 0, "local_revision": 0,
            "effective": configuration_values(config), "last_valid": configuration_values(config),
            "local_values": configuration_values(config),
            "candidate": None, "ack": None, "last_ack": None, "phase": "stable"}
        if (not isinstance(state, dict) or any(type(state.get(k)) is not int or state[k] < 0
                for k in ("remote_version", "local_revision"))):
            raise ValueError("CONFIG_RECOVERY_FAILED")
        for key in ("effective", "last_valid", "local_values"):
            if key in state:
                state[key] = configuration(state[key], effective=True)
        for key in ("ack", "last_ack"):
            if state.get(key) and "effective_config" in state[key]:
                state[key]["effective_config"] = configuration(state[key]["effective_config"], effective=True)
        yield state
        atomic_write_json(path, state)


def configured(config, values):
    values = configuration(values, effective=True)
    return replace(config, heartbeat_interval=values.get("heartbeat_interval", config.heartbeat_interval))


def restore_configuration(config):
    if not configuration_path(config).exists():
        return config
    note_local_configuration(config)
    with configuration_journal(config) as state:
        if state["phase"] == "applying":
            state["effective"] = state["last_valid"]
            state["phase"] = "stable"
            if state["candidate"]:
                state["ack"] = {"config_id": state["candidate"]["config_id"], "success": False,
                    "effective_config": state["effective"], "local_revision": state["local_revision"],
                    "error_code": "CONFIG_RECOVERY_FAILED"}
                state["candidate"] = None
        return configured(config, state["effective"])


def note_local_configuration(config, *, force=False):
    with configuration_journal(config) as state:
        values = configuration_values(config)
        configuration(values, effective=True)
        previous = state.get("local_values", values)
        changed = {key:value for key,value in values.items() if value != previous.get(key)}
        if force or changed:
            state["local_revision"] += 1
            state["effective"] = state["last_valid"] = {**state["effective"], **changed}
            state["phase"] = "stable"
            # Retain a staged web change so it can be rejected explicitly
            # against the new local revision after reconnecting.
        state["local_values"] = values


def stage_configuration(config, candidate):
    from .protocol import identifier
    if (set(candidate) != {"config_id", "version", "desired_config", "base_local_revision"}
            or type(candidate["version"]) is not int or candidate["version"] < 1
            or type(candidate["base_local_revision"]) is not int or candidate["base_local_revision"] < 0):
        raise ValueError("INVALID_CONFIGURATION")
    identifier(candidate["config_id"])
    # Stage invalid settings too, so the authenticated server receives a
    # durable failure rather than an endless unacknowledged retry.
    with configuration_journal(config) as state:
        if state["last_ack"] and state["last_ack"]["config_id"] == candidate["config_id"]:
            state["ack"] = state["last_ack"]
        elif state["candidate"] is None or candidate["version"] >= state["candidate"]["version"]:
            state["candidate"] = candidate


def apply_configuration(config, install, *, capturing=False):
    with configuration_journal(config) as state:
        candidate = state["candidate"]
        if not candidate or state["ack"] or capturing:
            return config
        result = {"config_id": candidate["config_id"], "local_revision": state["local_revision"]}
        if (candidate["version"] <= state["remote_version"]
                or candidate["base_local_revision"] != state["local_revision"]):
            result.update(success=False, error_code="CONFIG_VERSION_CONFLICT")
        else:
            try:
                desired = configuration(candidate["desired_config"])
                updated = configured(config, desired)
                state["phase"] = "applying"
                # Persist intent before invoking an application callback.
                atomic_write_json(configuration_path(config), state)
                install(updated)
                state["last_valid"] = state["effective"]
                state["effective"] = configuration_values(updated)
                config = updated
                result.update(success=True)
            except (ValueError, OSError):
                install(configured(config, state["last_valid"]))
                state["effective"] = state["last_valid"]
                result.update(success=False, error_code="CONFIG_APPLY_FAILED")
        result["effective_config"] = state["effective"]
        state["remote_version"] = max(state["remote_version"], candidate["version"])
        state["ack"] = state["last_ack"] = result
        state["candidate"] = None
        state["phase"] = "stable"
        return config
