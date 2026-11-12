
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from .boxes import is_box
from .settings_file import protected_config, read_settings


@dataclass(frozen=True)
class AgentConfig:
    box_id: str
    obs_host: str
    obs_port: int
    obs_password: str
    stream_url: str
    chunk_duration: int
    chunk_overlap: int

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
    obs_record_dir: str = ""
    smile_source: str = ""
    smile_format: str = "smile.json.v1"
    smile_command: str = ""
    smile_interval: float = 300.0
    smile_timeout: float = 300.0
    recording_retention_days: int = 7
    autonomy_hours: float = 24.0
    wav_budget_bytes: int = 5 * 1024**3
    reserve_bytes: int = 256 * 1024**2
    warning_hours: float = 4.0
    critical_hours: float = 1.0
    checkpoint_interval: float = 1.0
    supervisor_enabled: bool = False

    @classmethod
    def from_env(cls):
        path = os.getenv("PSYCODE_ENV_FILE", ".env")
        if protected_config(path):
            return cls.from_values(read_settings(path))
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

        password = get("OBSW_PASSWORD")

        if not password:
            raise ValueError(
                "OBSW_PASSWORD no está configurada"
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

        supervisor_flag = get(
            "SUPERVISOR_ENABLED", "false"
        ).strip().lower()
        if supervisor_flag not in {"true", "false"}:
            raise ValueError("SUPERVISOR_ENABLED_INVALID")

        return cls(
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
            recording_retention_days=int(get("RECORDING_RETENTION_DAYS", "7")),
            box_id=box_id,
            obs_host=get("OBSW_HOST", "127.0.0.1"),
            obs_port=int(get("OBSW_PORT", "4455")),
            obs_password=password,
            obs_record_dir=get("OBSW_RECORD_DIR", "").strip(),
            stream_url=get("STREAM_URL", ""),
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
            supervisor_enabled=(supervisor_flag == "true"),
        )


def state_root(config):
    return Path(getattr(config, "agent_state_root", "") or Path.home() / ".psycode" / "capture-agent-state")


def local_stream_url(box):
    return f"rtsp://127.0.0.1:8554/sala{box.removeprefix('box-')}"
