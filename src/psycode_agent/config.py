
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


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
        load_dotenv(os.getenv("PSYCODE_ENV_FILE", ".env"), interpolate=False)
        box_id = os.getenv("BOX_ID", "").strip()

        valid_boxes = {f"box-{n}" for n in range(3, 8)}

        if box_id not in valid_boxes:
            raise ValueError(
                "BOX_ID debe estar entre box-3 y box-7"
            )

        password = os.getenv("OBSW_PASSWORD")

        if not password:
            raise ValueError(
                "OBSW_PASSWORD no está configurada"
            )

        duration = int(os.getenv("CHUNK_DURATION", "10"))
        overlap = int(os.getenv("CHUNK_OVERLAP", "1"))

        if duration <= 0:
            raise ValueError(
                "CHUNK_DURATION debe ser mayor que cero"
            )

        if not 0 <= overlap < duration:
            raise ValueError(
                "CHUNK_OVERLAP debe ser menor que la duración"
            )

        # Configuración HTTP
        backend_url = os.getenv(
            "PSYCODE_INTERNAL_BASE_URL", ""
        ).strip().rstrip("/")

        agent_token = os.getenv(
            "PSYCODE_AGENT_TOKEN", ""
        ).strip()

        http_timeout = float(
            os.getenv("HTTP_TIMEOUT", "15")
        )

        max_retries = int(
            os.getenv("MAX_RETRIES", "3")
        )

        retry_backoff = float(
            os.getenv("RETRY_BACKOFF", "2")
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
            os.getenv("CONTROL_TICK_INTERVAL", "0.25")
        )

        heartbeat_interval = float(
            os.getenv("HEARTBEAT_INTERVAL", "30")
        )

        if control_tick_interval <= 0:
            raise ValueError("CONTROL_TICK_INTERVAL debe ser positivo")

        if heartbeat_interval <= 0:
            raise ValueError("HEARTBEAT_INTERVAL debe ser positivo")

        control_max_failures = int(
            os.getenv("CONTROL_MAX_FAILURES", "6")
        )

        if control_max_failures < 1:
            raise ValueError(
                "CONTROL_MAX_FAILURES debe ser al menos 1"
            )

        agent_state_root = Path(
            os.getenv(
                "AGENT_STATE_ROOT",
                str(Path.home() / ".psycode" / "capture-agent-state"),
            )
        ).expanduser()

        if not agent_state_root.is_absolute():
            raise ValueError("AGENT_STATE_ROOT debe ser una ruta absoluta")

        autonomy = float(os.getenv("AUTONOMY_HOURS", "24"))
        budget = int(os.getenv("WAV_BUDGET_BYTES", str(5 * 1024**3)))
        reserve = int(os.getenv("CLOSE_RESERVE_BYTES", str(256 * 1024**2)))
        warning = float(os.getenv("STORAGE_WARNING_HOURS", "4"))
        critical = float(os.getenv("STORAGE_CRITICAL_HOURS", "1"))
        checkpoint = float(os.getenv("CHECKPOINT_INTERVAL", "1"))
        import math
        if (not all(math.isfinite(v) for v in (autonomy, warning, critical, checkpoint))
                or min(autonomy, budget, reserve, warning, critical, checkpoint) <= 0
                or critical > warning or checkpoint > 1
                or budget < 32000 * duration / (duration - overlap) * autonomy * 3600):
            raise ValueError("INVALID_STORAGE_POLICY")

        supervisor_flag = os.getenv(
            "SUPERVISOR_ENABLED", "false"
        ).strip().lower()
        if supervisor_flag not in {"true", "false"}:
            raise ValueError("SUPERVISOR_ENABLED_INVALID")

        return cls(
            autonomy_hours=autonomy, wav_budget_bytes=budget, reserve_bytes=reserve,
            warning_hours=warning, critical_hours=critical, checkpoint_interval=checkpoint,
            websocket_url=os.getenv("PSYCODE_WEBSOCKET_URL", backend_url.replace("https://", "wss://").replace("http://", "ws://") + "/ws/v1/agents"),
            reconnect_max=float(os.getenv("RECONNECT_MAX", "30")),
            max_clock_skew=float(os.getenv("MAX_CLOCK_SKEW", "30")),
            min_free_bytes=int(os.getenv("MIN_FREE_BYTES", str(100 * 1024 * 1024))),
            smile_source=os.getenv("SMILE_SOURCE", ""),
            smile_format=os.getenv("SMILE_FORMAT", "smile.json.v1"),
            smile_command=os.getenv("SMILE_COMMAND", ""),
            smile_interval=float(os.getenv("SMILE_INTERVAL", "300")),
            smile_timeout=float(os.getenv("SMILE_TIMEOUT", "300")),
            recording_retention_days=int(os.getenv("RECORDING_RETENTION_DAYS", "7")),
            box_id=box_id,
            obs_host=os.getenv("OBSW_HOST", "127.0.0.1"),
            obs_port=int(os.getenv("OBSW_PORT", "4455")),
            obs_password=password,
            obs_record_dir=os.getenv("OBSW_RECORD_DIR", "").strip(),
            stream_url=os.getenv("STREAM_URL", ""),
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
