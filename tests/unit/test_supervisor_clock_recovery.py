
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from psycode_agent.supervisor_policy import SupervisorPolicy
from psycode_agent.supervisor_worker import IndependentSupervisor


class FakeClock:
    def __init__(self):
        self.mono = 100.0
        self.wall = datetime(2030, 1, 1, tzinfo=timezone.utc)

    def monotonic(self):
        return self.mono

    def utc(self):
        return self.wall


def make_policy(clock):
    return SupervisorPolicy(
        clock.wall + timedelta(seconds=30),
        monotonic_clock=clock.monotonic,
        utc_clock=clock.utc,
    )


def test_resume_after_authorization_end():
    clock = FakeClock()
    policy = make_policy(clock)
    clock.wall += timedelta(seconds=60)
    assert policy.evaluate() == "AUTHORIZATION_ENDED"
    assert policy.stop_state == "requested"


def test_backward_wall_clock_cannot_extend_authorization():
    clock = FakeClock()
    policy = make_policy(clock)
    clock.wall -= timedelta(hours=1)
    clock.mono += 31
    assert policy.evaluate() == "AUTHORIZATION_ENDED"


def test_monotonic_clock_reset_fails_safe():
    clock = FakeClock()
    policy = make_policy(clock)
    clock.mono -= 1
    assert policy.evaluate() == "MONOTONIC_CLOCK_RESET"
    assert policy.stop_state == "requested"


def test_stop_is_idempotent_and_failed_stop_can_retry():
    clock = FakeClock()
    policy = make_policy(clock)
    assert policy.request_stop("AGENT_STOPPED")
    assert not policy.request_stop("OTHER")
    assert policy.stop_reason == "AGENT_STOPPED"
    assert policy.executing()
    assert policy.failed()
    assert policy.executing()
    assert policy.confirmed()
    assert not policy.request_stop("RESTART")
    assert policy.stop_state == "confirmed"


def test_supervisor_publishes_status_while_watching(tmp_path):
    clock = FakeClock()
    config = SimpleNamespace(
        box_id="box-3",
        agent_state_root=str(tmp_path),
    )
    root = tmp_path / "box-3" / "supervisor"
    root.mkdir(parents=True)

    sid = str(uuid4())
    lid = str(uuid4())
    identity = {
        "version": 1,
        "box": "box-3",
        "session_id": sid,
        "lease_id": lid,
    }
    lease = root / (sid + ".lease.json")
    lease.write_text(json.dumps({
        **identity,
        "authorized_end": (
            clock.wall + timedelta(minutes=1)
        ).isoformat(),
    }), encoding="utf-8")
    (root / "active.json").write_text(
        json.dumps(identity), encoding="utf-8"
    )

    supervisor = IndependentSupervisor(
        config,
        lease,
        clock=clock.monotonic,
        utc_clock=clock.utc,
    )

    assert supervisor.tick() is False
    first = json.loads(supervisor.status_path.read_text())
    assert first["stop_state"] == "watching"
    assert first["heartbeat_age_seconds"] == 0.0

    clock.mono += 2
    assert supervisor.tick() is False
    second = json.loads(supervisor.status_path.read_text())
    assert second["heartbeat_age_seconds"] == 2.0
    assert second["stop_state"] == "watching"
