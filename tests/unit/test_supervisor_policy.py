from datetime import datetime, timedelta, timezone

from psycode_agent.supervisor_policy import SupervisorPolicy


def make_policy():
    now = [0.0]
    utc = [datetime(2026, 11, 5, 12, tzinfo=timezone.utc)]
    policy = SupervisorPolicy(
        authorized_end=utc[0] + timedelta(seconds=30),
        heartbeat_timeout=5,
        monotonic_clock=lambda: now[0],
        utc_clock=lambda: utc[0],
    )
    return policy, now, utc


def test_captura_autorizada_continua():
    policy, now, _ = make_policy()
    now[0] = 4
    policy.heartbeat()
    assert policy.evaluate() is None


def test_detiene_al_finalizar_autorizacion():
    policy, now, _ = make_policy()
    now[0] = 30
    assert policy.evaluate() == "AUTHORIZATION_ENDED"


def test_detecta_agente_bloqueado():
    policy, now, _ = make_policy()
    now[0] = 6
    assert policy.evaluate() == "AGENT_UNRESPONSIVE"


def test_detecta_fallo_de_captura():
    policy, _, _ = make_policy()
    assert policy.evaluate("AGENT_PCM_STALLED") == "CAPTURE_FAULT"


def test_reloj_atrasado_no_extiende_autorizacion():
    policy, now, utc = make_policy()
    utc[0] -= timedelta(hours=2)
    now[0] = 30
    assert policy.evaluate() == "AUTHORIZATION_ENDED"


def test_reloj_adelantado_detiene_y_no_reactiva():
    policy, _, utc = make_policy()
    utc[0] += timedelta(hours=2)
    assert policy.evaluate() == "AUTHORIZATION_ENDED"

    utc[0] -= timedelta(hours=2)
    assert policy.evaluate() == "AUTHORIZATION_ENDED"


def test_stop_idempotente_y_confirmacion():
    policy, _, _ = make_policy()
    assert policy.request_stop("AUTHORIZATION_ENDED")
    assert not policy.request_stop("CAPTURE_FAULT")
    assert policy.executing()
    assert policy.confirmed()
    assert not policy.executing()
    assert policy.snapshot()["stop_state"] == "confirmed"


def test_stop_fallido_permite_reintento():
    policy, _, _ = make_policy()
    policy.request_stop("CAPTURE_FAULT")
    assert policy.executing()
    assert policy.failed()
    assert policy.executing()
    assert policy.confirmed()
    assert policy.snapshot()["stop_reason"] == "CAPTURE_FAULT"


def test_stop_elapsed_measurement_survives_retries_and_idempotence():
    policy, monotonic, _ = make_policy()
    assert policy.request_stop("AGENT_UNRESPONSIVE")
    monotonic[0] = 2.0
    assert policy.executing()
    assert policy.failed()
    assert policy.snapshot()["stop_elapsed_seconds"] == 2.0
    monotonic[0] = 3.5
    assert policy.executing()
    assert policy.confirmed()
    assert policy.snapshot()["stop_elapsed_seconds"] == 3.5
    monotonic[0] = 10
    assert not policy.request_stop("OTHER")
    assert policy.snapshot()["stop_elapsed_seconds"] == 3.5
