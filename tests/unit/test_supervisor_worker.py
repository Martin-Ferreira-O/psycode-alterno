import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from psycode_agent.supervisor_worker import IndependentSupervisor


class FakeOBS:
    def __init__(self):
        self.recording = True
        self.streaming = True
        self.fail = False
        self.stop_calls = 0

    def connect(self):
        pass

    def stop_capture(self):
        self.stop_calls += 1
        if not self.fail:
            self.recording = False
            self.streaming = False

    def status(self):
        return {
            "recording": self.recording,
            "streaming": self.streaming,
        }

    def disconnect(self):
        pass


def setup_supervisor(tmp_path):
    now = [0.0]
    utc = [datetime(2026, 11, 5, 12, tzinfo=timezone.utc)]
    session_id = str(uuid4())
    lease_id = str(uuid4())

    root = tmp_path / "box-3" / "supervisor"
    root.mkdir(parents=True)

    identity = {
        "version": 1,
        "box": "box-3",
        "session_id": session_id,
        "lease_id": lease_id,
    }

    lease = root / (session_id + ".lease.json")
    lease.write_text(json.dumps({
        **identity,
        "authorized_end": (
            utc[0] + timedelta(seconds=30)
        ).isoformat(),
    }), encoding="utf-8")

    (root / "active.json").write_text(
        json.dumps(identity), encoding="utf-8"
    )

    obs = FakeOBS()
    config = SimpleNamespace(
        box_id="box-3",
        agent_state_root=str(tmp_path),
    )
    supervisor = IndependentSupervisor(
        config,
        lease,
        controller_factory=lambda _: obs,
        clock=lambda: now[0],
        utc_clock=lambda: utc[0],
        heartbeat_timeout=5,
    )
    return supervisor, obs, now, utc


def heartbeat(supervisor, sequence, **extra):
    supervisor.heartbeat_path.write_text(
        json.dumps({
            "version": 1,
            "session_id": supervisor.session_id,
            "lease_id": supervisor.lease_id,
            "sequence": sequence,
            **extra,
        }),
        encoding="utf-8",
    )


def test_no_detiene_captura_vigente(tmp_path):
    supervisor, obs, now, _ = setup_supervisor(tmp_path)
    heartbeat(supervisor, 0)
    assert not supervisor.tick()

    now[0] = 3
    heartbeat(supervisor, 1)
    assert not supervisor.tick()
    assert obs.stop_calls == 0


def test_detiene_si_agente_no_responde(tmp_path):
    supervisor, obs, now, _ = setup_supervisor(tmp_path)
    now[0] = 6
    assert supervisor.tick()
    assert obs.stop_calls == 1
    assert supervisor.policy.stop_reason == "AGENT_UNRESPONSIVE"
    assert supervisor.policy.stop_state == "confirmed"


def test_expiracion_detiene_aunque_lleguen_senales(tmp_path):
    supervisor, obs, now, _ = setup_supervisor(tmp_path)
    now[0] = 30
    heartbeat(supervisor, 1)
    assert supervisor.tick()
    assert obs.stop_calls == 1
    assert supervisor.policy.stop_reason == "AUTHORIZATION_ENDED"


def test_solicitud_detiene_una_sola_vez(tmp_path):
    supervisor, obs, _, _ = setup_supervisor(tmp_path)
    heartbeat(supervisor, 1, stop_requested=True)

    assert supervisor.tick()
    assert supervisor.tick()
    assert obs.stop_calls == 1

    saved = json.loads(
        supervisor.status_path.read_text(encoding="utf-8")
    )
    assert saved["stop_state"] == "confirmed"
    assert saved["obs"] == {
        "recording": False,
        "streaming": False,
    }


def test_fallo_obs_se_registra_y_reintenta(tmp_path):
    supervisor, obs, now, _ = setup_supervisor(tmp_path)
    obs.fail = True
    now[0] = 6

    assert not supervisor.tick()
    assert supervisor.policy.stop_state == "failed"

    obs.fail = False
    assert supervisor.tick()
    assert supervisor.policy.stop_state == "confirmed"
    assert obs.stop_calls == 2


def test_supervisor_antiguo_no_detiene_nueva_sesion(tmp_path):
    supervisor, obs, now, _ = setup_supervisor(tmp_path)

    newer = {
        "version": 1,
        "box": "box-3",
        "session_id": str(uuid4()),
        "lease_id": str(uuid4()),
    }
    supervisor.active_path.write_text(
        json.dumps(newer), encoding="utf-8"
    )

    now[0] = 30
    assert supervisor.tick()
    assert supervisor.superseded
    assert obs.stop_calls == 0


def test_heartbeat_repetido_no_simula_progreso(tmp_path):
    supervisor, obs, now, _ = setup_supervisor(tmp_path)
    heartbeat(supervisor, 1)
    assert not supervisor.tick()

    now[0] = 6
    assert supervisor.tick()
    assert obs.stop_calls == 1
    assert supervisor.policy.stop_reason == "AGENT_UNRESPONSIVE"


def test_fallo_de_captura_solicita_parada(tmp_path):
    supervisor, obs, _, _ = setup_supervisor(tmp_path)
    heartbeat(supervisor, 1, capture_fault="AGENT_PCM_STALLED")

    assert supervisor.tick()
    assert obs.stop_calls == 1
    assert supervisor.policy.stop_reason == "CAPTURE_FAULT"


def test_reanudacion_detecta_autorizacion_vencida(tmp_path):
    from datetime import timedelta

    supervisor, obs, monotonic, utc = setup_supervisor(tmp_path)

    heartbeat(supervisor, 0)
    assert not supervisor.tick()

    # Simula suspension: transcurre tiempo UTC sin avance monot?nico.
    monotonic[0] = 0.1
    utc[0] += timedelta(seconds=45)

    heartbeat(supervisor, 1)

    assert supervisor.tick()
    assert supervisor.policy.stop_reason == "AUTHORIZATION_ENDED"
    assert supervisor.policy.stop_state == "confirmed"
    assert obs.stop_calls == 1


def test_reloj_adelantado_no_extiende_autorizacion(tmp_path):
    from datetime import timedelta

    supervisor, obs, monotonic, utc = setup_supervisor(tmp_path)

    monotonic[0] = 2
    utc[0] += timedelta(minutes=5)
    heartbeat(supervisor, 1)

    assert supervisor.tick()
    assert supervisor.policy.stop_reason == "AUTHORIZATION_ENDED"
    assert obs.stop_calls == 1


def test_reloj_atrasado_no_extiende_limite_monotonico(tmp_path):
    from datetime import timedelta

    supervisor, obs, monotonic, utc = setup_supervisor(tmp_path)

    heartbeat(supervisor, 0)
    assert not supervisor.tick()

    # El reloj UTC retrocede, pero el plazo monot?nico vence.
    utc[0] -= timedelta(minutes=5)
    monotonic[0] = 31
    heartbeat(supervisor, 1)

    assert supervisor.tick()
    assert supervisor.policy.stop_reason == "AUTHORIZATION_ENDED"
    assert obs.stop_calls == 1


def test_reanudacion_no_reactiva_sesion_vencida(tmp_path):
    from datetime import timedelta

    supervisor, obs, monotonic, utc = setup_supervisor(tmp_path)

    utc[0] += timedelta(seconds=40)
    assert supervisor.tick()

    # Nuevos heartbeats no autorizan reiniciar la captura.
    monotonic[0] = 41
    heartbeat(supervisor, 5)

    assert supervisor.tick()
    assert supervisor.policy.stop_state == "confirmed"
    assert obs.stop_calls == 1
